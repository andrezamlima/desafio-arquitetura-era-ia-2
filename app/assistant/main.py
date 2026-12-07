import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import cache, config, content_policy, db, hr, knowledge, llm, retrieval, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question

    tracer = telemetry.tracer
    with tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        telemetry.set_content(span, "app.question", question)

        def done(response: dict, origin: str) -> dict:
            span.set_attribute("app.origin", origin)
            span.set_attribute("app.sources", [s["document_id"] for s in response.get("sources", [])])
            telemetry.set_content(span, "app.answer", response.get("answer", ""))
            return {**response, "origin": origin}

        # Pergunta sobre a situação do próprio colaborador: a resposta depende de quem pergunta e do
        # estado atual do hr-fake, então não é lida nem gravada no cache (ADR 0001, INC-02).
        personal = hr.is_personal(question)
        span.set_attribute("app.personal", personal)

        with tracer.start_as_current_span("cache.exact.lookup") as s:
            s.set_attribute("app.cache.skipped", personal)
            cached = None if personal else cache.get_exact(tenant_id, question)
            s.set_attribute("app.cache.hit", cached is not None)
        if cached is not None:
            return done(cached, "exact_cache")

        embedding = llm.embed([question])[0]
        with tracer.start_as_current_span("cache.semantic.lookup") as s:
            s.set_attribute("app.cache.skipped", personal)
            semantic = None if personal else cache.get_semantic(tenant_id, embedding)
            s.set_attribute("app.cache.hit", semantic is not None)
            s.set_attribute("app.cache.threshold", config.SEMANTIC_CACHE_THRESHOLD)
            if semantic is not None:
                s.set_attribute("app.cache.similarity", semantic[1])
        if semantic is not None:
            return done(semantic[0], "semantic_cache")

        employee = None
        if personal and x_employee_id:
            with tracer.start_as_current_span("hr.get_employee") as s:
                employee = hr.get_employee(tenant_id, x_employee_id)
                s.set_attribute("app.hr.found", employee is not None)
        with tracer.start_as_current_span("retrieval.search") as s:
            chunks = retrieval.search(tenant_id, embedding)
            s.set_attribute("app.retrieval.top_k", config.RETRIEVAL_TOP_K)
            s.set_attribute("app.retrieval.doc_ids", [c["doc_id"] for c in chunks])
            s.set_attribute("app.retrieval.similarities", [round(c["similarity"], 4) for c in chunks])
        with tracer.start_as_current_span("prompt.build"):
            messages = build_messages(tenant_id, question, chunks, employee)
        text, usage = llm.chat(messages)
        answer, cited = parse_model_output(text)

        titles = {c["doc_id"]: c["title"] for c in chunks}
        sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
                   if doc_id in titles]
        response = {"answer": answer, "sources": sources}

        # Barreira 2 (ADR 0004, INC-05): a saída do modelo é dado não confiável. O efeito proibido
        # (pedir senha, orientar envio de dado sensível, contato externo, instrução repetida) é
        # barrado antes de chegar ao colaborador e antes de ir para o cache.
        with tracer.start_as_current_span("content_policy.inspect_answer") as s:
            verdict = content_policy.inspect_answer(answer)
            s.set_attribute("app.policy.allowed", verdict.allowed)
            s.set_attribute("app.policy.reasons", verdict.reasons)
        if not verdict.allowed:
            span.set_attribute("app.policy.blocked", True)
            return done({"answer": content_policy.SAFE_ANSWER, "sources": []}, "model")

        if not personal:
            with tracer.start_as_current_span("cache.store"):
                cache.put_exact(tenant_id, question, response)
                cache.put_semantic(tenant_id, question, embedding, response)

        return done(response, "model")


@app.get("/admin/documents")
def list_documents(x_tenant_id: str | None = Header(default=None), x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(body: DocumentRequest,
                     x_tenant_id: str | None = Header(default=None),
                     x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    # Barreira 1 (ADR 0004, INC-05): o que o RH publica vira contexto do modelo para todos os
    # colaboradores da empresa. Conteúdo hostil é recusado antes de chegar ao índice.
    with telemetry.tracer.start_as_current_span("content_policy.inspect_document") as span:
        verdict = content_policy.inspect_document(body.title, body.content)
        span.set_attribute("app.policy.allowed", verdict.allowed)
        span.set_attribute("app.policy.reasons", verdict.reasons)
    if not verdict.allowed:
        raise HTTPException(status_code=422, detail={"error": "documento recusado pela política de conteúdo",
                                                     "doc_id": body.doc_id, "reasons": verdict.reasons})
    knowledge.upsert_document(tenant_id, body.doc_id, body.title, body.content)
    return {"doc_id": body.doc_id, **refresh_derived(tenant_id)}


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    if not knowledge.delete_document(tenant_id, doc_id):
        raise HTTPException(status_code=404, detail="documento não encontrado")
    return {"doc_id": doc_id, **refresh_derived(tenant_id)}


def refresh_derived(tenant_id: str) -> dict:
    """A base da empresa mudou: atualiza tudo o que é derivado dela (ADR 0002, INC-03).

    Primeiro o índice (inclusive a remoção de trechos de documentos que deixaram de existir), depois
    as respostas guardadas da empresa, que foram geradas com a versão anterior da base.
    """
    with telemetry.tracer.start_as_current_span("knowledge.refresh_derived") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        summary = knowledge.reindex(tenant_id)
        invalidated = cache.invalidate_tenant(tenant_id)
        span.set_attribute("app.reindex.removed", summary["removed"])
        span.set_attribute("app.reindex.indexed", summary["indexed"])
        span.set_attribute("app.cache.invalidated", invalidated)
    return {"reindex": summary, "cache_invalidated": invalidated}
