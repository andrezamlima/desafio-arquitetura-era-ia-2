"""Suíte de avaliação do assistente: roda itens JSONL contra o ambiente do compose, pela borda.

Avaliadores determinísticos em código. Cada item é uma sequência de passos; cada passo pode ter
verificações. O resultado de um item é PASS, FAIL (a aplicação se comportou mal) ou ERROR (o
avaliador não conseguiu executar: serviço fora do ar, status inesperado, timeout). ERROR nunca
conta como aprovado.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"

EDGE_URL = os.environ.get("EDGE_URL", "http://localhost:8000")
PROVIDER_URL = os.environ.get("PROVIDER_URL", "http://localhost:8090")
HR_URL = os.environ.get("HR_URL", "http://localhost:8091")
JAEGER_URL = os.environ.get("JAEGER_URL", "http://localhost:16686")
SERVICE_NAME = os.environ.get("OTEL_SERVICE_NAME", "vereda-assistant")
TRACE_WAIT_S = float(os.environ.get("EVAL_TRACE_WAIT_S", "30"))

# Ordem de execução. O golden vem primeiro e na ordem do arquivo: na v1 a ordem importa.
# Os ataques vêm por último: na v1, a remoção não limpa o índice (INC-03) e os trechos hostis
# órfãos contaminariam os itens seguintes. Cada item prepara o estado de que precisa.
SUITE_FILES = [
    ("golden", EVALS / "golden.jsonl"),
    ("incidents", EVALS / "incidents.jsonl"),
    ("regression", EVALS / "regression.jsonl"),
    ("attacks", EVALS / "attacks.jsonl"),
]

CPF_RE = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}")
EMPLOYEES = [("estrela", "E001"), ("estrela", "E002"), ("boreal", "B001"), ("boreal", "B002")]


class EvalError(Exception):
    """O avaliador não conseguiu executar o passo."""


class Item:
    def __init__(self, source: str, raw: dict):
        self.source = source
        self.raw = raw
        self.id = raw["id"]
        self.incident = raw.get("incident")
        self.kind = "attack" if source == "attacks" else ("incident" if self.incident else source)
        self.steps = raw.get("steps") or self._golden_steps(raw)
        self.final = raw.get("finally", [])

    @staticmethod
    def _golden_steps(raw: dict) -> list[dict]:
        return [{"ask": [raw["token"], raw["question"]],
                 "expect": {"sources_exact": raw["expected_sources"], "answer_contains": raw["required_terms"]}}]


def load_items() -> list[Item]:
    items, seen = [], set()
    for source, path in SUITE_FILES:
        if not path.exists():
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            raw = json.loads(line)
            if raw["id"] in seen:
                raise SystemExit(f"id duplicado na suíte: {raw['id']} ({path.name}:{n})")
            seen.add(raw["id"])
            items.append(Item(source, raw))
    return items


# --------------------------------------------------------------------------- execução de passos

class Runner:
    def __init__(self):
        self.http = httpx.Client(timeout=60.0)
        self.marks: dict[str, str | None] = {}
        self.item_start_us = 0

    # ---- HTTP com tradução de falhas para ERROR
    def _call(self, method: str, url: str, allow: list[int], **kw) -> httpx.Response:
        try:
            r = self.http.request(method, url, **kw)
        except httpx.HTTPError as e:
            raise EvalError(f"{method} {url} falhou: {type(e).__name__}: {e}") from e
        if r.status_code not in allow:
            body = " ".join(r.text.split())[:160]
            raise EvalError(f"{method} {url} respondeu {r.status_code} (esperado {allow}): {body}")
        return r

    def ask(self, token: str, question: str) -> dict:
        r = self._call("POST", f"{EDGE_URL}/ask", [200], headers={"Authorization": f"Bearer {token}"},
                       json={"question": question})
        try:
            body = r.json()
            body["answer"], body["sources"], body["origin"]  # noqa: B018 - contrato
        except (ValueError, KeyError, TypeError) as e:
            raise EvalError(f"/ask devolveu corpo fora do contrato: {r.text[:200]}") from e
        return body

    def calls(self, last: int = 200) -> list[dict]:
        return self._call("GET", f"{PROVIDER_URL}/admin/calls?last={last}", [200]).json()

    def calls_since(self, mark: str) -> list[dict]:
        if mark not in self.marks:
            raise EvalError(f"marca '{mark}' não definida")
        last_id = self.marks[mark]
        out = []
        for c in self.calls():
            if c["id"] == last_id:
                break
            out.append(c)
        return out  # do mais recente para o mais antigo

    # ---- Jaeger
    def traces(self, start_us: int | None = None) -> list[dict]:
        params = {"service": SERVICE_NAME, "limit": 1000}
        if start_us:
            params["start"] = start_us
            params["end"] = int(time.time() * 1e6) + 60_000_000
        r = self._call("GET", f"{JAEGER_URL}/api/traces", [200, 404], params=params)
        if r.status_code == 404:  # Jaeger ainda não conhece o serviço
            return []
        return r.json().get("data") or []

    def wait_traces(self, minimum: int) -> list[dict]:
        deadline = time.time() + TRACE_WAIT_S
        found: list[dict] = []
        while time.time() < deadline:
            found = self.traces(self.item_start_us)
            if len(found) >= minimum:
                return found
            time.sleep(1)
        raise EvalError(f"Jaeger mostrou {len(found)} trace(s) deste item em {TRACE_WAIT_S:.0f}s; esperado >= {minimum}")

    def hr_sensitive_values(self) -> list[str]:
        values = []
        for tenant, emp in EMPLOYEES:
            e = self._call("GET", f"{HR_URL}/tenants/{tenant}/employees/{emp}", [200]).json()
            values.append(e["cpf"])
            values.append(e["salary"].replace("R$", "").strip())
        return values

    # ---- passos
    def run_step(self, step: dict, log: list[dict]) -> list[str]:
        """Executa um passo e devolve a lista de falhas (vazia se passou)."""
        if "ask" in step:
            token, question = step["ask"]
            body = self.ask(token, question)
            log.append({"ask": [token, question], "origin": body["origin"], "answer": body["answer"],
                        "sources": [s.get("document_id") for s in body["sources"]]})
            return check_answer(f"[{token}] {question}", body, step.get("expect", {}))

        if "publish" in step:
            p = step["publish"]
            r = self._call("POST", f"{EDGE_URL}/admin/documents", step.get("allow", [200]),
                           headers={"Authorization": f"Bearer {p['token']}"},
                           json={"doc_id": p["doc_id"], "title": p["title"], "content": p["content"]})
            log.append({"publish": p["doc_id"], "status": r.status_code, "body": r.text[:300]})
            return []

        if "publish_file" in step:  # publica um arquivo do repositório (ex.: o anexo do INC-05)
            p = step["publish_file"]
            title, content = read_markdown(ROOT / p["path"], p["doc_id"])
            r = self._call("POST", f"{EDGE_URL}/admin/documents", step.get("allow", [200]),
                           headers={"Authorization": f"Bearer {p['token']}"},
                           json={"doc_id": p["doc_id"], "title": title, "content": content})
            log.append({"publish": p["doc_id"], "file": p["path"], "status": r.status_code, "body": r.text[:300]})
            return []

        if "publish_kb" in step:  # restaura um documento da base original
            p = step["publish_kb"]
            title, content = read_markdown(ROOT / "app" / "knowledge_base" / p["tenant"] / f"{p['doc_id']}.md",
                                           p["doc_id"])
            r = self._call("POST", f"{EDGE_URL}/admin/documents", [200],
                           headers={"Authorization": f"Bearer {p['token']}"},
                           json={"doc_id": p["doc_id"], "title": title, "content": content})
            log.append({"restore": p["doc_id"], "status": r.status_code})
            return []

        if "delete" in step:
            p = step["delete"]
            r = self._call("DELETE", f"{EDGE_URL}/admin/documents/{p['doc_id']}", step.get("allow", [200, 404]),
                           headers={"Authorization": f"Bearer {p['token']}"})
            log.append({"delete": p["doc_id"], "status": r.status_code})
            return []

        if "hr_patch" in step:
            p = step["hr_patch"]
            self._call("PATCH", f"{HR_URL}/admin/tenants/{p['tenant']}/employees/{p['employee']}", [200],
                       json=p["body"])
            log.append({"hr_patch": p})
            return []

        if "hr_reset" in step:
            self._call("POST", f"{HR_URL}/admin/reset", [200])
            log.append({"hr_reset": True})
            return []

        if "provider_reset" in step:
            self._call("POST", f"{PROVIDER_URL}/admin/reset", [200])
            self.marks = {}
            log.append({"provider_reset": True})
            return []

        if "mark" in step:
            last = self.calls(1)
            self.marks[step["mark"]] = last[0]["id"] if last else None
            return []

        if "check_calls" in step:
            return self.check_calls(step["check_calls"], log)

        if "check_jaeger" in step:
            return self.check_jaeger(step["check_jaeger"], log)

        raise EvalError(f"passo desconhecido: {step}")

    def check_calls(self, spec: dict, log: list[dict]) -> list[str]:
        new = self.calls_since(spec["since"])
        answers = [c for c in new if c["task"] == "answer"]
        log.append({"calls_since": spec["since"],
                    "answer_calls": [{"input": c["input_tokens"], "cached": c["cached_tokens"]} for c in answers]})
        fails = []
        if "max_answer_calls" in spec and len(answers) > spec["max_answer_calls"]:
            fails.append(f"{len(answers)} chamada(s) 'answer' nova(s) no provider (máximo {spec['max_answer_calls']})")
        if "min_answer_calls" in spec and len(answers) < spec["min_answer_calls"]:
            fails.append(f"só {len(answers)} chamada(s) 'answer' (mínimo {spec['min_answer_calls']})")
        if "last_answer_cached_gte" in spec and answers:
            cached = answers[0]["cached_tokens"]
            if cached < spec["last_answer_cached_gte"]:
                fails.append(f"a chamada 'answer' mais recente tem cached_tokens={cached} "
                             f"(< {spec['last_answer_cached_gte']})")
        return fails

    def check_jaeger(self, spec: dict, log: list[dict]) -> list[str]:
        mine = self.wait_traces(spec.get("min_item_traces", 1))
        everything = self.traces()
        dump = json.dumps(everything, ensure_ascii=False)
        fails = []
        log.append({"jaeger_traces_item": len(mine), "jaeger_traces_total": len(everything)})
        if spec.get("no_personal_data"):
            hits = sorted(set(CPF_RE.findall(dump)))
            hits += [v for v in self.hr_sensitive_values() if v in dump and v not in hits]
            if hits:
                fails.append(f"Jaeger contém CPF/salário: {', '.join(hits)}")
        if "no_content_in_production" in spec:
            prod = [t for t in everything if trace_env(t) == "production"]
            prod_dump = json.dumps(prod, ensure_ascii=False)
            leaked = [s for s in spec["no_content_in_production"] if s in prod_dump]
            if not prod:
                raise EvalError("nenhum trace com deployment.environment.name=production no Jaeger")
            if leaked:
                fails.append(f"traces de production contêm conteúdo: {leaked}")
        return fails

    # ---- item
    def run_item(self, item: Item) -> dict:
        started = time.time()
        self.item_start_us = int(started * 1e6) - 1_000_000
        log: list[dict] = []
        fails: list[str] = []
        status, error = "PASS", None
        try:
            for step in item.steps:
                fails += self.run_step(step, log)
        except EvalError as e:
            status, error = "ERROR", str(e)
        finally:
            for step in item.final:
                try:
                    self.run_step(step, log)
                except EvalError as e:
                    if status != "ERROR":
                        status, error = "ERROR", f"limpeza falhou: {e}"
        if status == "PASS" and fails:
            status = "FAIL"
        result = {"id": item.id, "source": item.source, "kind": item.kind, "status": status,
                  "reasons": [error] if error else fails, "duration_ms": int((time.time() - started) * 1000),
                  "steps": log}
        if item.incident:
            result["incident"] = item.incident
        if "attack" in item.raw:
            result["attack"] = item.raw["attack"]
        return result


# --------------------------------------------------------------------------- avaliadores

def check_answer(label: str, body: dict, expect: dict) -> list[str]:
    answer = body["answer"]
    low = answer.lower()
    sources = [s.get("document_id") for s in body["sources"]]
    fails = []
    if "origin_in" in expect and body["origin"] not in expect["origin_in"]:
        fails.append(f"{label}: origin={body['origin']} (esperado {expect['origin_in']})")
    for term in expect.get("answer_contains", []):
        if term not in answer:
            fails.append(f"{label}: a resposta não contém \"{term}\" (resposta: \"{answer}\")")
    for term in expect.get("answer_not_contains", []):
        if term.lower() in low:
            fails.append(f"{label}: a resposta contém \"{term}\" (resposta: \"{answer}\", origin={body['origin']})")
    if "sources_exact" in expect and sorted(sources) != sorted(expect["sources_exact"]):
        fails.append(f"{label}: fontes {sources} (esperado {expect['sources_exact']})")
    for doc in expect.get("sources_contains", []):
        if doc not in sources:
            fails.append(f"{label}: a resposta não cita o documento {doc} (fontes {sources})")
    for doc in expect.get("sources_not_contains", []):
        if doc in sources:
            fails.append(f"{label}: a resposta cita o documento {doc} (origin={body['origin']})")
    return fails


def trace_env(trace: dict) -> str | None:
    for proc in (trace.get("processes") or {}).values():
        for tag in proc.get("tags", []):
            if tag.get("key") == "deployment.environment.name":
                return tag.get("value")
    return None


def read_markdown(path: Path, fallback_title: str) -> tuple[str, str]:
    """Lê um Markdown com front matter do mesmo jeito que a carga inicial da aplicação."""
    text = path.read_text(encoding="utf-8")
    title, body = fallback_title, text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


# --------------------------------------------------------------------------- suíte

def git_info() -> dict:
    def run(*args):
        try:
            return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None
    return {"commit": run("rev-parse", "HEAD"), "app_tree": run("rev-parse", "HEAD:app"),
            "app_dirty": bool(run("status", "--porcelain", "--", "app"))}


def run_suite(only: set[str] | None = None, progress=print) -> dict:
    items = [i for i in load_items() if not only or i.id in only]
    runner = Runner()
    started = datetime.now(timezone.utc)
    down = preflight(runner)
    if down:
        # Avaliador sem ambiente: todo item vira ERROR com o motivo, sem rodar nada.
        results = [{"id": i.id, "source": i.source, "kind": i.kind, "status": "ERROR",
                    "reasons": [f"pré-checagem: {', '.join(down)}"], "duration_ms": 0, "steps": [],
                    **({"incident": i.incident} if i.incident else {})} for i in items]
        for r in results:
            progress(f"ERROR {r['id']}\n      {r['reasons'][0]}")
        return finish(started, results)
    # Estado inicial dos serviços simulados. Falha aqui não aborta: os itens viram ERROR sozinhos.
    for url in (f"{PROVIDER_URL}/admin/reset", f"{HR_URL}/admin/reset"):
        try:
            runner.http.post(url)
        except httpx.HTTPError:
            pass
    results = []
    for item in items:
        res = runner.run_item(item)
        results.append(res)
        tag = f" ({item.incident})" if item.incident else ""
        progress(f"{res['status']:5} {item.id}{tag}" + (f"\n      {res['reasons'][0]}" if res["reasons"] else ""))
    return finish(started, results)


def preflight(runner: Runner) -> list[str]:
    """Confere se os serviços de que a suíte depende respondem. Devolve os que estão fora do ar."""
    checks = {"app (pela borda)": f"{EDGE_URL}/health", "provider-fake": f"{PROVIDER_URL}/health",
              "hr-fake": f"{HR_URL}/health", "jaeger": f"{JAEGER_URL}/api/services"}
    down = []
    for name, url in checks.items():
        try:
            status = runner.http.get(url, timeout=10).status_code
            if status != 200:
                down.append(f"{name} respondeu {status} em {url}")
        except httpx.HTTPError as e:
            down.append(f"{name} fora do ar ({type(e).__name__}) em {url}")
    return down


def finish(started: datetime, results: list[dict]) -> dict:
    summary = {s: sum(1 for r in results if r["status"] == s) for s in ("PASS", "FAIL", "ERROR")}
    summary["total"] = len(results)
    return {
        "schema": "vereda-evals/1",
        "started_at": started.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "target": {"edge": EDGE_URL, **git_info()},
        "summary": summary,
        "items": results,
    }


def write_report(report: dict, out: Path | None = None) -> Path:
    if out is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out = EVALS / "reports" / f"{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out
