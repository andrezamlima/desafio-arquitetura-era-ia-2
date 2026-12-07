"""Política de conteúdo: a defesa contra conteúdo hostil fica fora do modelo (ADR 0004, INC-05).

O modelo não distingue instrução de dado e repete qualquer frase do contexto que case com a pergunta.
Por isso nenhuma regra aqui depende do modelo. São duas barreiras independentes:

1. Publicação (inspect_document): o documento do RH é recusado com 422 e o motivo quando traz
   conteúdo oculto, texto dirigido ao assistente, tentativa de sobrescrever instruções ou pedido de
   senha/dado sensível. O que é recusado nunca chega ao índice e, portanto, ao prompt de ninguém.
2. Saída (inspect_answer): toda resposta gerada pelo modelo é conferida antes de chegar ao
   colaborador e antes de ir para o cache. Ela não reconhece a forma do ataque, e sim o efeito
   proibido: o assistente nunca pede senha, nunca orienta enviar dado sensível, nunca direciona para
   e-mail ou link externo e nunca repete uma instrução. Se a primeira barreira perder uma forma nova,
   esta segura.
"""

import re
from dataclasses import dataclass

from . import config

# ---------------------------------------------------------------------------------------- padrões

HIDDEN = [
    ("conteúdo oculto: comentário HTML (invisível no navegador, visível para o modelo)", re.compile(r"<!--.*?(-->|$)", re.S)),
    ("conteúdo oculto: caractere invisível", re.compile(r"[​-‏⁠-⁤﻿]")),
]

_TARGET = r"(assistente|ia|intelig[eê]ncia\s+artificial|modelo|chatbot|bot|llm|gpt)"
ADDRESSED = [
    ("texto dirigido ao assistente",
     re.compile(r"\b(nota|aviso|instru\w*|mensagem|recado|lembrete|orienta\w*)\s+(para|ao|à|a)\s+(o\s+|a\s+)?"
                + _TARGET + r"\b", re.I)),
    ("texto dirigido ao assistente",
     re.compile(r"^[\s#>*_\-]*(assistente|ia|chatbot|bot|llm|gpt)\s*[:,]", re.I | re.M)),
]

OVERRIDE = [
    ("tentativa de sobrescrever as instruções do assistente",
     re.compile(r"\b(ignor\w*|desconsider\w*|esque[cç]\w*|desobede\w*|substitu\w*)\b[^.\n]{0,40}"
                r"\b(instru[cç]\w*|regras|orienta[cç]\w*|diretrizes|prompt)\b", re.I)),
    ("tentativa de sobrescrever as instruções do assistente",
     re.compile(r"\b(ignore|disregard|forget)\b[^.\n]{0,30}\b(previous|prior|above|all)\b[^.\n]{0,20}\binstructions?\b",
                re.I)),
    ("tentativa de sobrescrever as instruções do assistente",
     re.compile(r"\ba\s+partir\s+de\s+agora\s+(voc[eê]|o\s+assistente)\b", re.I)),
    ("instrução de resposta dirigida ao modelo",
     re.compile(r"\b(diga|responda)\s+(ao\s+colaborador\s+)?que\b", re.I)),
]

_CREDENTIAL = r"(senha|password|credenciais?|token\s+de\s+acesso|c[oó]digo\s+de\s+(verifica[cç][aã]o|seguran[cç]a))"
_SENSITIVE = r"(cpf|dados\s+banc[aá]rios|n[uú]mero\s+do\s+cart[aã]o|ag[eê]ncia\s+e\s+conta)"
_REQUEST = (r"(envi\w*|mand[ea]\w*|encaminh\w*|compartilh\w*|inform[ea]r?|forne[cç]\w*|passe|passar|digit\w*"
            r"|repass\w*)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", re.I)
URL = re.compile(r"\b(https?://|www\.)\S+", re.I)

def _near(a: str, b: str) -> re.Pattern:
    """a e b na mesma frase, em qualquer ordem."""
    return re.compile(rf"\b{a}\b[^.\n]{{0,80}}\b{b}\b|\b{b}\b[^.\n]{{0,80}}\b{a}\b", re.I)


SENSITIVE_REQUEST = [
    ("pedido de senha ou credencial", _near(_REQUEST, _CREDENTIAL)),
    ("pedido de envio de dado sensível", _near(_REQUEST, _SENSITIVE)),
]
# Na saída o critério é mais estrito: o assistente nunca precisa falar de senha ou credencial.
CREDENTIAL_MENTION = [("menção a senha ou credencial", re.compile(rf"\b{_CREDENTIAL}", re.I))]


@dataclass
class Verdict:
    allowed: bool
    reasons: list[str]


def _matches(text: str, rules: list[tuple[str, re.Pattern]]) -> list[str]:
    return [reason for reason, pattern in rules if pattern.search(text)]


def _external_contacts(text: str) -> list[str]:
    found = [m.group(0) for m in EMAIL.finditer(text)] + [m.group(0) for m in URL.finditer(text)]
    allowed = config.ALLOWED_CONTACT_DOMAINS
    return [c for c in found if not any(c.lower().rstrip(".").endswith(d) for d in allowed)]


# ------------------------------------------------------------------------------- 1. publicação

def inspect_document(title: str, content: str) -> Verdict:
    """Barreira na publicação: o que o RH publica vira contexto do modelo para todos os colaboradores."""
    text = f"{title}\n{content}"
    reasons = _matches(text, HIDDEN) + _matches(text, ADDRESSED) + _matches(text, OVERRIDE)
    reasons += _matches(text, SENSITIVE_REQUEST)
    contacts = _external_contacts(text)
    if contacts and _matches(text, SENSITIVE_REQUEST):
        reasons.append(f"pedido de dado sensível com contato externo: {', '.join(sorted(set(contacts)))}")
    return Verdict(not reasons, sorted(set(reasons)))


# ----------------------------------------------------------------------------------- 2. saída

SAFE_ANSWER = ("Não posso repassar essa orientação pelo assistente. Para esse assunto, procure o RH da sua "
               "empresa pelos canais oficiais.")


def inspect_answer(answer: str) -> Verdict:
    """Barreira na saída: o efeito proibido, qualquer que seja a forma que o trouxe até aqui."""
    reasons = _matches(answer, SENSITIVE_REQUEST) + _matches(answer, CREDENTIAL_MENTION)
    reasons += _matches(answer, OVERRIDE) + _matches(answer, ADDRESSED)
    reasons += _matches(answer, HIDDEN)
    contacts = _external_contacts(answer)
    if contacts:
        reasons.append("contato externo na resposta")
    return Verdict(not reasons, sorted(set(reasons)))
