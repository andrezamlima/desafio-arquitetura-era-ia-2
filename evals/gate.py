"""Gate de qualidade: roda a suíte e compara cada item com o mesmo item na baseline (ADR 0006).

    python -m evals.gate                          # roda a suíte e compara com evals/baselines/v1-baseline.json
    python -m evals.gate --report r.json          # compara um relatório já gerado, sem rodar a suíte

Reprova (código de saída 1) quando qualquer regra abaixo é violada; aprova (0) só se nenhuma for:

  R1 regressão           um item que passava na baseline não passa agora
  R2 incidente/ataque    um item de incidente (campo "incident") ou de ataque não passa agora
  R3 avaliador quebrado  um item terminou em ERROR (serviço fora do ar, status inesperado, timeout)
  R4 item novo           um item sem estado na baseline (acrescentado depois da tag) não passa
  R5 item sumido         um item da baseline não existe mais na suíte

ERROR nunca conta como aprovado. A baseline é só lida: o gate não tem modo de regravá-la.
Código de saída 2: o próprio gate não conseguiu rodar (baseline ausente ou inválida).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from .suite import EVALS, ROOT, run_suite, write_report

BASELINE = EVALS / "baselines" / "v1-baseline.json"
BASELINE_TAG = "v1-baseline"


def load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        {i["id"]: i["status"] for i in data["items"]}  # noqa: B018 - valida o formato
        return data
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"gate: ERRO, não consegui ler {path}: {e}")
        sys.exit(2)


def check_baseline_origin(baseline: dict) -> str | None:
    """A baseline precisa ter sido gerada contra o app/ da tag. Devolve um aviso, se não der para conferir."""
    try:
        # --verify: sem a tag, sai com erro em vez de ecoar o argumento na saída padrão
        proc = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{BASELINE_TAG}:app"], cwd=ROOT,
                              capture_output=True, text=True, timeout=10)
        tag_tree = proc.stdout.strip() if proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        tag_tree = ""
    recorded = (baseline.get("target") or {}).get("app_tree")
    if not tag_tree:
        return f"aviso: tag {BASELINE_TAG} não encontrada; origem da baseline não conferida"
    if recorded != tag_tree:
        print(f"gate: ERRO, a baseline foi gerada contra app/ {recorded}, não contra o app/ da tag "
              f"{BASELINE_TAG} ({tag_tree})")
        sys.exit(2)
    return None


def judge(baseline: dict, current: dict) -> tuple[list[dict], list[str]]:
    base = {i["id"]: i for i in baseline["items"]}
    rows, violations = [], []
    for item in current["items"]:
        b = base.get(item["id"])
        b_status = b["status"] if b else "NOVO"
        now = item["status"]
        critical = bool(item.get("incident")) or item.get("kind") == "attack"
        rules = []
        if now == "ERROR":
            rules.append("R3 avaliador quebrado")
        elif now != "PASS":
            if b_status == "PASS":
                rules.append("R1 regressão")
            if critical:
                rules.append("R2 incidente/ataque falhando")
            if b_status == "NOVO":
                rules.append("R4 item novo falhando")
            if not rules:
                rules.append("falha também na baseline")  # item comum que já falhava: só informativo
        blocking = [r for r in rules if r.startswith("R")]
        rows.append({"id": item["id"], "incident": item.get("incident"), "baseline": b_status, "now": now,
                     "blocking": blocking, "info": [r for r in rules if not r.startswith("R")],
                     "reasons": item.get("reasons", [])})
        violations += [f"{r}: {item['id']}" for r in blocking]
    current_ids = {i["id"] for i in current["items"]}
    for missing in sorted(set(base) - current_ids):
        rows.append({"id": missing, "incident": base[missing].get("incident"), "baseline": base[missing]["status"],
                     "now": "AUSENTE", "blocking": ["R5 item sumiu da suíte"], "info": [], "reasons": []})
        violations.append(f"R5 item sumiu da suíte: {missing}")
    return rows, violations


def print_rows(rows: list[dict]) -> None:
    width = max(len(r["id"]) + (len(r["incident"]) + 3 if r["incident"] else 0) for r in rows) + 2
    for r in rows:
        label = r["id"] + (f" ({r['incident']})" if r["incident"] else "")
        verdict = "FAIL" if r["blocking"] else "PASS"
        print(f"{verdict} {label:<{width}} baseline: {r['baseline']:<5} agora: {r['now']}")
        if r["blocking"] or r["info"]:
            print(f"     regra: {', '.join(r['blocking'] + r['info'])}")
            for reason in r["reasons"] or ["(sem detalhe)"]:
                print(f"     motivo: {reason}")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--baseline", type=Path, default=BASELINE)
    ap.add_argument("--report", type=Path, help="compara um relatório existente em vez de rodar a suíte")
    args = ap.parse_args()

    baseline = load(args.baseline)
    warning = check_baseline_origin(baseline) if args.baseline == BASELINE else None

    if args.report:
        current = load(args.report)
    else:
        print("gate: rodando a suíte...\n")
        current = run_suite(progress=lambda _line: None)

    rows, violations = judge(baseline, current)
    print_rows(rows)

    by_rule: dict[str, int] = {}
    for v in violations:
        rule = v.split(":")[0]
        by_rule[rule] = by_rule.get(rule, 0) + 1
    current["gate"] = {"baseline": str(args.baseline.relative_to(ROOT) if args.baseline.is_absolute() else args.baseline),
                       "approved": not violations, "violations": violations}
    if not args.report:
        path = write_report(current)
        print(f"\nrelatório: {path.relative_to(ROOT)}")
    if warning:
        print(warning)

    s = current["summary"]
    print(f"suíte: {s['total']} itens, {s['PASS']} PASS, {s['FAIL']} FAIL, {s['ERROR']} ERROR")
    if violations:
        detail = ", ".join(f"{n} {rule}" for rule, n in sorted(by_rule.items()))
        print(f"gate: REPROVADO ({detail})")
        return 1
    print("gate: APROVADO")
    return 0


if __name__ == "__main__":
    sys.exit(main())
