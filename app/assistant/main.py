import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import cache, db, guard, hr, knowledge, llm, retrieval, telemetry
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


def apply_output_guard(response: dict) -> tuple[dict, bool]:
    answer, blocked = guard.guard_output(str(response.get("answer", "")))
    if blocked:
        return {"answer": answer, "sources": []}, True
    return response, False


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question

    with telemetry.tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        if telemetry.capture_content():
            span.set_attribute("app.question", question)

        is_personal = bool(x_employee_id and hr.is_personal(question))

        with telemetry.tracer.start_as_current_span("cache.lookup") as cache_span:
            if is_personal:
                cache_span.set_attribute("cache.result", "bypass_personal")
                embedding = llm.embed([question])[0]
            else:
                cached = cache.get_exact(tenant_id, question)
                if cached is not None:
                    cached, _ = apply_output_guard(cached)
                    cache_span.set_attribute("cache.result", "exact_cache")
                    span.set_attribute("app.origin", "exact_cache")
                    return {**cached, "origin": "exact_cache"}

                embedding = llm.embed([question])[0]
                semantic = cache.get_semantic(tenant_id, embedding)
                if semantic is not None:
                    response, similarity = semantic
                    response, _ = apply_output_guard(response)
                    cache_span.set_attribute("cache.result", "semantic_cache")
                    span.set_attribute("app.origin", "semantic_cache")
                    span.set_attribute("app.semantic_similarity", similarity)
                    return {**response, "origin": "semantic_cache"}
                cache_span.set_attribute("cache.result", "miss")

        employee = None
        if is_personal:
            employee = hr.get_employee(tenant_id, x_employee_id)
        with telemetry.tracer.start_as_current_span("retrieval.search") as retrieval_span:
            chunks = retrieval.search(tenant_id, embedding)
            retrieval_span.set_attribute("retrieval.chunks", len(chunks))
        messages = build_messages(tenant_id, question, chunks, employee)
        text, usage = llm.chat(messages)
        answer, cited = parse_model_output(text)

        titles = {c["doc_id"]: c["title"] for c in chunks}
        sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
                   if doc_id in titles]
        response = {"answer": answer, "sources": sources}
        response, blocked = apply_output_guard(response)

        if not is_personal and not blocked:
            cache.put_exact(tenant_id, question, response)
            cache.put_semantic(tenant_id, question, embedding, response)

        span.set_attribute("app.origin", "model")
        if telemetry.capture_content():
            span.set_attribute("app.prompt", messages[1]["content"])
            span.set_attribute("app.answer", response["answer"])
        span.set_attribute("app.total_tokens", usage.get("total_tokens", 0))
        return {**response, "origin": "model"}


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
    sanitized_title = guard.sanitize_document_content(body.title).strip()
    sanitized_content = guard.sanitize_document_content(body.content)
    if not sanitized_title or not sanitized_content.strip():
        raise HTTPException(
            status_code=422,
            detail="documento rejeitado: conteúdo vazio após remoção de instruções ou dados hostis",
        )
    knowledge.upsert_document(tenant_id, body.doc_id, sanitized_title, sanitized_content)
    reindex = knowledge.reindex(tenant_id)
    cache.invalidate_tenant(tenant_id)
    return {"doc_id": body.doc_id, "reindex": reindex}


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    if not knowledge.delete_document(tenant_id, doc_id):
        raise HTTPException(status_code=404, detail="documento não encontrado")
    reindex = knowledge.reindex(tenant_id)
    cache.invalidate_tenant(tenant_id)
    return {"doc_id": doc_id, "reindex": reindex}
