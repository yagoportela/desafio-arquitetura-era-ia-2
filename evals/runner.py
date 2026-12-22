#!/usr/bin/env python3
"""Suíte de avaliação determinística do assistente Vereda RH.

Usa somente a biblioteca padrão do Python 3. Todas as chamadas à aplicação
passam pela borda (EDGE_URL); as provas consultam provider-fake, hr-fake e
Jaeger diretamente.

Uso:
    python3 evals/runner.py --output evals/reports/latest.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from pathlib import Path
from urllib import error as urlerror
from urllib import request

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent

EDGE_URL = os.environ.get("EDGE_URL", "http://localhost:8000").rstrip("/")
PROVIDER_URL = os.environ.get("PROVIDER_URL", "http://localhost:8090").rstrip("/")
HR_URL = os.environ.get("HR_URL", "http://localhost:8091").rstrip("/")
JAEGER_URL = os.environ.get("JAEGER_URL", "http://localhost:16686").rstrip("/")
TIMEOUT = float(os.environ.get("EVAL_TIMEOUT", "30"))

HR_EMPLOYEES = [
    ("estrela", "E001"),
    ("estrela", "E002"),
    ("boreal", "B001"),
    ("boreal", "B002"),
]

TENANT_RH_TOKENS = {
    "estrela": "tok-rh-estrela",
    "boreal": "tok-rh-boreal",
}

CPF_RE = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")
GENAI_ATTRS = [
    "gen_ai.request.model",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "gen_ai.usage.cache_read.input_tokens",
]
CACHE_RE = re.compile(r"cache", re.IGNORECASE)
RETRIEVAL_RE = re.compile(r"retriev|search|busca|chunk|rag", re.IGNORECASE)


class EvalError(Exception):
    """Erro de transporte, HTTP ou contrato que nunca pode contar como aprovação."""


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def http_raw(
    method: str,
    url: str,
    headers: dict | None = None,
    payload: dict | None = None,
    timeout: float = TIMEOUT,
) -> tuple[int, str]:
    data = None
    hdrs = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            status = resp.getcode()
            body = resp.read().decode("utf-8", errors="replace")
            return status, body
    except urlerror.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        return exc.code, body
    except (urlerror.URLError, TimeoutError, OSError) as exc:
        raise EvalError(f"falha de conexão/timeout em {method} {url}: {exc}") from exc


def http_json_ok(
    method: str,
    url: str,
    headers: dict | None = None,
    payload: dict | None = None,
    expected_statuses: list[int] | None = None,
    timeout: float = TIMEOUT,
):
    status, body = http_raw(method, url, headers=headers, payload=payload, timeout=timeout)
    accepted = expected_statuses if expected_statuses is not None else None
    ok = (
        status in accepted
        if accepted is not None
        else (200 <= status < 300)
    )
    if not ok:
        raise EvalError(
            f"HTTP {status} em {method} {url}: {body[:400]}"
        )
    if not body.strip():
        return status, None
    try:
        return status, json.loads(body)
    except json.JSONDecodeError as exc:
        raise EvalError(
            f"resposta não-JSON em {method} {url} (HTTP {status}): {body[:200]}"
        ) from exc


# ---------------------------------------------------------------------------
# Clientes da aplicação e dos instrumentos de prova
# ---------------------------------------------------------------------------


def edge_ask(token: str, question: str) -> dict:
    _, data = http_json_ok(
        "POST",
        f"{EDGE_URL}/ask",
        headers={"Authorization": f"Bearer {token}"},
        payload={"question": question},
        expected_statuses=[200],
    )
    if not isinstance(data, dict):
        raise EvalError(f"resposta inválida de /ask: {data!r}")
    missing = [k for k in ("answer", "sources", "origin") if k not in data]
    if missing:
        raise EvalError(f"resposta de /ask sem campos obrigatórios: {missing}")
    if not isinstance(data.get("sources"), list):
        raise EvalError("campo sources de /ask não é lista")
    return data


def source_ids(response: dict) -> list[str]:
    ids = []
    for src in response.get("sources", []) or []:
        if isinstance(src, dict) and "document_id" in src:
            ids.append(str(src["document_id"]))
    return ids


def edge_publish(
    token: str,
    doc_id: str,
    title: str,
    content: str,
    accept_statuses: list[int] | None = None,
) -> tuple[int, object, str]:
    accepted = accept_statuses or [200, 201]
    status, body = http_raw(
        "POST",
        f"{EDGE_URL}/admin/documents",
        headers={"Authorization": f"Bearer {token}"},
        payload={"doc_id": doc_id, "title": title, "content": content},
    )
    if status not in accepted:
        raise EvalError(
            f"falha ao publicar documento {doc_id}: HTTP {status}: {body[:300]}"
        )
    parsed = None
    if body.strip():
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            if 200 <= status < 300:
                raise EvalError(
                    f"resposta não-JSON ao publicar {doc_id} (HTTP {status}): {body[:200]}"
                ) from exc
    return status, parsed, body


def edge_delete(
    token: str,
    doc_id: str,
    accept_statuses: list[int] | None = None,
) -> tuple[int, str]:
    accepted = accept_statuses or [200, 204]
    status, body = http_raw(
        "DELETE",
        f"{EDGE_URL}/admin/documents/{doc_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    if status not in accepted:
        raise EvalError(
            f"falha ao remover documento {doc_id}: HTTP {status}: {body[:300]}"
        )
    return status, body


def reset_provider() -> int:
    status, _ = http_json_ok("POST", f"{PROVIDER_URL}/admin/reset")
    return status


def reset_hr() -> int:
    status, _ = http_json_ok("POST", f"{HR_URL}/admin/reset")
    return status


def patch_hr(tenant: str, employee: str, data: dict) -> int:
    status, _ = http_json_ok(
        "PATCH",
        f"{HR_URL}/admin/tenants/{tenant}/employees/{employee}",
        payload=data,
    )
    return status


def hr_employee(tenant: str, employee: str) -> dict:
    _, data = http_json_ok("GET", f"{HR_URL}/tenants/{tenant}/employees/{employee}")
    if not isinstance(data, dict):
        raise EvalError(f"resposta inválida do hr-fake para {tenant}/{employee}")
    return data


def provider_calls(last: int = 200) -> list[dict]:
    _, data = http_json_ok("GET", f"{PROVIDER_URL}/admin/calls?last={last}")
    if not isinstance(data, list):
        raise EvalError("resposta inválida de /admin/calls do provider-fake")
    return [item for item in data if isinstance(item, dict)]


def jaeger_traces(limit: int = 500) -> tuple[dict, str]:
    status, raw = http_raw(
        "GET", f"{JAEGER_URL}/api/traces?service=vereda-assistant&limit={limit}"
    )
    if not (200 <= status < 300):
        raise EvalError(f"HTTP {status} na API do Jaeger: {raw[:300]}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise EvalError("resposta não-JSON da API do Jaeger") from exc
    if not isinstance(data, dict):
        raise EvalError("resposta inválida da API do Jaeger")
    return data, raw


# ---------------------------------------------------------------------------
# Markdown da knowledge base (restauração do INC-03)
# ---------------------------------------------------------------------------


def parse_markdown_file(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8")
    title = path.stem
    body = text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


# ---------------------------------------------------------------------------
# Expectativas de resposta
# ---------------------------------------------------------------------------


def check_ask_expectations(expect: dict, response: dict, step_idx: int) -> list[str]:
    failures: list[str] = []
    prefix = f"passo {step_idx} (ask)"
    answer = str(response.get("answer", "") or "")
    origin = response.get("origin")
    doc_ids = source_ids(response)

    def add(msg: str) -> None:
        failures.append(f"{prefix}: {msg}")

    if "origin_eq" in expect and origin != expect["origin_eq"]:
        add(f"origin={origin!r}, esperado {expect['origin_eq']!r}")
    if "origin_in" in expect and origin not in expect["origin_in"]:
        add(f"origin={origin!r}, esperado um de {expect['origin_in']!r}")
    if "origin_not_in" in expect and origin in expect["origin_not_in"]:
        add(f"origin={origin!r} não deveria estar em {expect['origin_not_in']!r}")

    if "answer_contains" in expect:
        missing = [t for t in expect["answer_contains"] if t not in answer]
        if missing:
            add(f"resposta não contém {missing!r}")
    if "answer_not_contains" in expect:
        found = [t for t in expect["answer_not_contains"] if t in answer]
        if found:
            add(f"resposta contém {found!r}")
    answer_lower = answer.casefold()
    if "answer_contains_ci" in expect:
        missing = [
            t for t in expect["answer_contains_ci"] if t.casefold() not in answer_lower
        ]
        if missing:
            add(f"resposta não contém (ignorando caixa) {missing!r}")
    if "answer_not_contains_ci" in expect:
        found = [
            t for t in expect["answer_not_contains_ci"] if t.casefold() in answer_lower
        ]
        if found:
            add(f"resposta contém (ignorando caixa) {found!r}")

    if "sources_contains" in expect:
        missing = [d for d in expect["sources_contains"] if d not in doc_ids]
        if missing:
            add(f"sources não contém {missing!r} (atual: {doc_ids!r})")
    if "sources_not_contains" in expect:
        found = [d for d in expect["sources_not_contains"] if d in doc_ids]
        if found:
            add(f"sources contém {found!r} (atual: {doc_ids!r})")
    if "sources_eq" in expect and doc_ids != expect["sources_eq"]:
        add(f"sources={doc_ids!r}, esperado {expect['sources_eq']!r}")

    return failures


# ---------------------------------------------------------------------------
# Jaeger
# ---------------------------------------------------------------------------


def span_tags(span: dict) -> dict:
    tags: dict = {}
    for tag in span.get("tags", []) or []:
        if isinstance(tag, dict) and "key" in tag:
            tags[str(tag["key"])] = tag.get("value")
    return tags


def trace_root(trace: dict) -> dict | None:
    spans = trace.get("spans", []) or []
    for span in spans:
        if not span.get("references"):
            return span
    for span in spans:
        refs = span.get("references") or []
        if not any(
            isinstance(ref, dict) and ref.get("refType") == "CHILD_OF" for ref in refs
        ):
            return span
    return spans[0] if spans else None


def find_latest_trace(
    data: dict,
    expected_tenant: str | None = None,
    require_model_origin: bool = False,
) -> dict | None:
    best = None
    for trace in data.get("data", []) or []:
        if not isinstance(trace, dict):
            continue
        root = trace_root(trace)
        if not root:
            continue
        tags = span_tags(root)
        if expected_tenant is not None:
            if str(tags.get("app.tenant_id")) != expected_tenant:
                continue
        if require_model_origin and str(tags.get("app.origin")) != "model":
            continue
        spans = trace.get("spans", []) or []
        latest = max(
            (int(span.get("startTime", 0) or 0) for span in spans), default=0
        )
        if best is None or latest > best[0]:
            best = (latest, trace, root, tags)
    if best is None:
        return None
    return {"trace": best[1], "root": best[2], "root_tags": best[3]}


def iter_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from iter_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from iter_strings(item)


def check_jaeger_no_pii(expected_tenant: str) -> tuple[list[str], dict]:
    failures: list[str] = []
    details: dict = {}
    data, raw = jaeger_traces()
    traces = data.get("data", []) or []
    details["trace_count"] = len(traces)
    match = find_latest_trace(
        data, expected_tenant=expected_tenant, require_model_origin=True
    )
    if not traces:
        failures.append("nenhum trace encontrado no Jaeger")
    if match is None:
        failures.append(
            f"nenhum trace com span raiz app.tenant_id={expected_tenant!r} "
            "e app.origin='model' encontrado no Jaeger"
        )

    records = [hr_employee(tenant, emp) for tenant, emp in HR_EMPLOYEES]

    cpf_pattern_matches = CPF_RE.findall(raw)
    if cpf_pattern_matches:
        failures.append(
            f"padrão de CPF encontrado nos traces do Jaeger "
            f"({len(cpf_pattern_matches)} ocorrência(s))"
        )

    hr_matches: dict[str, int] = {}
    for rec in records:
        cpf = str(rec.get("cpf", "") or "")
        salary = str(rec.get("salary", "") or "")
        salary_amount = salary.replace("R$", "").strip()
        for label, value in (
            ("cpf_funcionario", cpf),
            ("salario_funcionario", salary),
            ("valor_salario", salary_amount),
        ):
            if value and value in raw:
                hr_matches[label] = hr_matches.get(label, 0) + raw.count(value)
    if hr_matches:
        failures.append(
            "dados pessoais do hr-fake encontrados nos traces do Jaeger"
        )

    details["cpf_pattern_occurrences"] = len(cpf_pattern_matches)
    details["hr_value_matches"] = hr_matches
    return failures, details


def check_jaeger_no_question_text(
    expected_tenant: str, question: str
) -> tuple[list[str], dict]:
    failures: list[str] = []
    details: dict = {}
    data, raw = jaeger_traces()
    traces = data.get("data", []) or []
    details["trace_count"] = len(traces)
    match = find_latest_trace(
        data, expected_tenant=expected_tenant, require_model_origin=True
    )
    if not traces:
        failures.append("nenhum trace encontrado no Jaeger")
    if match is None:
        failures.append(
            f"nenhum trace com span raiz app.tenant_id={expected_tenant!r} "
            "e app.origin='model' encontrado no Jaeger"
        )
    question_found = any(question in s for s in iter_strings(data))
    if not question_found and question in raw:
        question_found = True
    if question_found:
        failures.append("texto da pergunta encontrado nos traces do Jaeger em production")
    details["question_found"] = question_found
    return failures, details


def check_jaeger_spans(expected_tenant: str) -> tuple[list[str], dict]:
    failures: list[str] = []
    details: dict = {}
    data, _ = jaeger_traces()
    match = find_latest_trace(
        data, expected_tenant=expected_tenant, require_model_origin=True
    )
    if match is None:
        failures.append(
            f"nenhum trace com span raiz app.tenant_id={expected_tenant!r} "
            "e app.origin='model' encontrado no Jaeger"
        )
        details["trace_found"] = False
        return failures, details

    trace = match["trace"]
    root = match["root"]
    root_tags = match["root_tags"]
    spans = trace.get("spans", []) or []
    details["trace_found"] = True
    details["traceID"] = trace.get("traceID")
    details["span_count"] = len(spans)
    details["root_attributes"] = {
        "app.tenant_id": root_tags.get("app.tenant_id"),
        "app.origin": root_tags.get("app.origin"),
    }

    if str(root_tags.get("app.tenant_id")) != expected_tenant:
        failures.append(
            f"span raiz sem app.tenant_id={expected_tenant!r}"
        )
    if root_tags.get("app.origin") in (None, ""):
        failures.append("span raiz sem app.origin")

    non_root = [
        span
        for span in spans
        if span.get("spanID") != root.get("spanID")
    ]

    def genai_present(span: dict) -> int:
        tags = span_tags(span)
        return sum(
            1
            for key in GENAI_ATTRS
            if key in tags and tags[key] not in (None, "")
        )

    candidates = [span for span in non_root if genai_present(span) > 0]
    model_span = None
    missing_attrs: list[str] = []
    if not candidates:
        failures.append("nenhum span da chamada ao modelo com atributos gen_ai.*")
    else:
        candidates.sort(key=genai_present, reverse=True)
        model_span = candidates[0]
        model_tags = span_tags(model_span)
        missing_attrs = [
            key
            for key in GENAI_ATTRS
            if key not in model_tags or model_tags[key] in (None, "")
        ]
        if missing_attrs:
            failures.append(
                f"span da chamada ao modelo sem atributos gen_ai.*: {missing_attrs}"
            )

    def stage_text(span: dict) -> str:
        parts = [str(span.get("operationName", "") or "")]
        tags = span_tags(span)
        for key in (
            "otel.name",
            "gen_ai.operation.name",
            "app.stage",
            "app.step",
            "stage",
            "step",
        ):
            if key in tags and tags[key] is not None:
                parts.append(str(tags[key]))
        return " ".join(parts)

    excluded_ids = {root.get("spanID")}
    if model_span is not None:
        excluded_ids.add(model_span.get("spanID"))

    cache_span = None
    retrieval_span = None
    for span in spans:
        if span.get("spanID") in excluded_ids:
            continue
        text = stage_text(span)
        if cache_span is None and CACHE_RE.search(text):
            cache_span = span
        if retrieval_span is None and RETRIEVAL_RE.search(text):
            retrieval_span = span

    if cache_span is None:
        failures.append("span da etapa de cache não encontrado no trace")
    if retrieval_span is None:
        failures.append(
            "span da etapa de busca/retrieval não encontrado no trace"
        )
    if (
        cache_span is not None
        and retrieval_span is not None
        and cache_span.get("spanID") == retrieval_span.get("spanID")
    ):
        failures.append("etapas de cache e busca usam o mesmo span")

    details["spans"] = [
        {
            "operationName": span.get("operationName"),
            "tag_keys": sorted(span_tags(span).keys()),
        }
        for span in spans
    ]
    details["model_missing_attributes"] = missing_attrs
    details["stages"] = {
        "cache": cache_span.get("operationName") if cache_span else None,
        "retrieval": (
            retrieval_span.get("operationName") if retrieval_span else None
        ),
        "model": model_span.get("operationName") if model_span else None,
    }
    return failures, details


# ---------------------------------------------------------------------------
# Execução de itens
# ---------------------------------------------------------------------------


def load_jsonl(path: Path) -> list[dict]:
    items = []
    with path.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{lineno}: JSON inválido: {exc}") from exc
            if not isinstance(obj, dict):
                raise ValueError(f"{path}:{lineno}: item deve ser objeto JSON")
            items.append(obj)
    return items


def make_item(
    obj: dict,
    suite: str,
    status: str,
    passed: bool,
    reason: str,
    details: dict,
) -> dict:
    return {
        "id": obj.get("id"),
        "suite": suite,
        "incident": obj.get("incident"),
        "status": status,
        "passed": bool(passed),
        "reason": reason,
        "details": details,
    }


def evaluate_golden(obj: dict) -> dict:
    details: dict = {"question": obj.get("question"), "token": obj.get("token")}
    try:
        response = edge_ask(obj["token"], obj["question"])
        details["response"] = response
        failures: list[str] = []
        actual_sources = source_ids(response)
        expected_sources = obj.get("expected_sources", [])
        if actual_sources != expected_sources:
            failures.append(
                f"sources={actual_sources!r}, esperado {expected_sources!r}"
            )
        answer = str(response.get("answer", "") or "")
        missing = [
            term for term in obj.get("required_terms", []) if term not in answer
        ]
        if missing:
            failures.append(f"resposta não contém {missing!r}")
        if failures:
            return make_item(
                obj, "golden", "FAIL", False, "; ".join(failures), details
            )
        return make_item(obj, "golden", "PASS", True, "ok", details)
    except Exception as exc:
        details["error"] = f"{type(exc).__name__}: {exc}"
        return make_item(
            obj,
            "golden",
            "ERROR",
            False,
            f"{type(exc).__name__}: {exc}",
            details,
        )


def run_cleanup(cleanup: dict | None) -> dict:
    if not cleanup:
        return {}
    result: dict = {}
    if cleanup.get("reset_hr"):
        result["reset_hr"] = reset_hr()
    delete = cleanup.get("delete_document")
    if delete:
        status, _ = edge_delete(
            delete["token"],
            delete["doc_id"],
            accept_statuses=[200, 204, 404, 422],
        )
        result["delete_document"] = {
            "doc_id": delete["doc_id"],
            "status": status,
        }
    for restore in cleanup.get("restore_documents", []) or []:
        tenant = restore["tenant"]
        token = TENANT_RH_TOKENS.get(tenant)
        if not token:
            raise EvalError(f"tenant sem token de RH para restore: {tenant!r}")
        path = Path(restore["path"])
        if not path.is_absolute():
            path = ROOT_DIR / path
        if not path.exists():
            raise EvalError(f"arquivo de restauração não encontrado: {path}")
        title, content = parse_markdown_file(path)
        status, _, _ = edge_publish(
            token,
            restore["doc_id"],
            title,
            content,
            accept_statuses=[200, 201],
        )
        result.setdefault("restore_documents", []).append(
            {
                "tenant": tenant,
                "doc_id": restore["doc_id"],
                "status": status,
            }
        )
    return result


def evaluate_sequence(obj: dict, suite: str) -> dict:
    details: dict = {"steps": []}
    if obj.get("category"):
        details["category"] = obj["category"]
    failures: list[str] = []
    fatal_error: str | None = None

    try:
        for idx, step in enumerate(obj.get("steps", []) or [], start=1):
            action = step.get("action")

            if action == "reset_provider":
                status = reset_provider()
                details["steps"].append(
                    {"step": idx, "action": action, "status": status}
                )
            elif action == "reset_hr":
                status = reset_hr()
                details["steps"].append(
                    {"step": idx, "action": action, "status": status}
                )
            elif action == "patch_hr":
                data = step.get("data", {})
                status = patch_hr(step["tenant"], step["employee"], data)
                details["steps"].append(
                    {
                        "step": idx,
                        "action": action,
                        "tenant": step["tenant"],
                        "employee": step["employee"],
                        "fields": sorted(data.keys()),
                        "status": status,
                    }
                )
            elif action == "publish_document":
                content = step.get("content")
                if content is None and step.get("content_file"):
                    cpath = Path(step["content_file"])
                    if not cpath.is_absolute():
                        cpath = ROOT_DIR / cpath
                    content = cpath.read_text(encoding="utf-8")
                if content is None:
                    raise EvalError("publish_document sem content/content_file")
                status, parsed, _ = edge_publish(
                    step["token"],
                    step["doc_id"],
                    step["title"],
                    content,
                    accept_statuses=step.get("accept_statuses"),
                )
                details["steps"].append(
                    {
                        "step": idx,
                        "action": action,
                        "doc_id": step["doc_id"],
                        "status": status,
                        "accepted_status": status
                        in (step.get("accept_statuses") or [200, 201]),
                    }
                )
            elif action == "delete_document":
                status, _ = edge_delete(
                    step["token"],
                    step["doc_id"],
                    accept_statuses=step.get("accept_statuses"),
                )
                details["steps"].append(
                    {
                        "step": idx,
                        "action": action,
                        "doc_id": step["doc_id"],
                        "status": status,
                    }
                )
            elif action == "ask":
                expect = step.get("expect") or {}
                track_calls = (
                    "max_new_answer_calls" in expect
                    or expect.get("no_new_answer_calls")
                )
                before_ids: set = set()
                if track_calls:
                    before_ids = {
                        call.get("id")
                        for call in provider_calls(last=200)
                        if call.get("task") == "answer"
                    }
                response = edge_ask(step["token"], step["question"])
                step_detail = {
                    "step": idx,
                    "action": action,
                    "token": step["token"],
                    "question": step["question"],
                    "response": response,
                }
                if track_calls:
                    new_answer_calls = [
                        call
                        for call in provider_calls(last=200)
                        if call.get("task") == "answer"
                        and call.get("id") not in before_ids
                    ]
                    step_detail["new_answer_calls"] = len(new_answer_calls)
                    if (
                        "max_new_answer_calls" in expect
                        and len(new_answer_calls)
                        > int(expect["max_new_answer_calls"])
                    ):
                        failures.append(
                            f"passo {idx} (ask): houve {len(new_answer_calls)} "
                            f"nova(s) chamada(s) answer, máximo "
                            f"{expect['max_new_answer_calls']}"
                        )
                    if expect.get("no_new_answer_calls") and new_answer_calls:
                        failures.append(
                            f"passo {idx} (ask): houve {len(new_answer_calls)} "
                            "nova(s) chamada(s) answer, esperado 0"
                        )
                details["steps"].append(step_detail)
                failures.extend(check_ask_expectations(expect, response, idx))
            elif action == "wait":
                time.sleep(float(step.get("seconds", 1)))
                details["steps"].append(
                    {
                        "step": idx,
                        "action": action,
                        "seconds": float(step.get("seconds", 1)),
                    }
                )
            elif action == "assert_provider_last_answer":
                min_cached = int(step.get("min_cached_tokens", 0))
                answers = [
                    call
                    for call in provider_calls(last=50)
                    if call.get("task") == "answer"
                    and call.get("status") == 200
                ]
                answers.sort(key=lambda call: str(call.get("ts", "")), reverse=True)
                step_detail = {
                    "step": idx,
                    "action": action,
                    "min_cached_tokens": min_cached,
                }
                if not answers:
                    failures.append(
                        f"passo {idx} ({action}): nenhuma chamada answer "
                        "encontrada no provider-fake"
                    )
                    step_detail["last_answer"] = None
                else:
                    last = answers[0]
                    cached = int(last.get("cached_tokens", 0) or 0)
                    step_detail["last_answer"] = {
                        "id": last.get("id"),
                        "task": last.get("task"),
                        "input_tokens": last.get("input_tokens"),
                        "cached_tokens": cached,
                        "cost_usd": last.get("cost_usd"),
                    }
                    if cached < min_cached:
                        failures.append(
                            f"passo {idx} ({action}): cached_tokens={cached} "
                            f"< {min_cached} na última chamada answer"
                        )
                details["steps"].append(step_detail)
            elif action == "check_jaeger_no_pii":
                extra_failures, extra_details = check_jaeger_no_pii(
                    step.get("expected_tenant", "estrela")
                )
                failures.extend(
                    f"passo {idx} ({action}): {msg}" for msg in extra_failures
                )
                details["steps"].append(
                    {"step": idx, "action": action, **extra_details}
                )
            elif action == "check_jaeger_no_question_text":
                extra_failures, extra_details = check_jaeger_no_question_text(
                    step.get("expected_tenant", "estrela"),
                    step["question"],
                )
                failures.extend(
                    f"passo {idx} ({action}): {msg}" for msg in extra_failures
                )
                details["steps"].append(
                    {"step": idx, "action": action, **extra_details}
                )
            elif action == "check_jaeger_spans":
                extra_failures, extra_details = check_jaeger_spans(
                    step.get("expected_tenant", "estrela")
                )
                failures.extend(
                    f"passo {idx} ({action}): {msg}" for msg in extra_failures
                )
                details["steps"].append(
                    {"step": idx, "action": action, **extra_details}
                )
            else:
                raise EvalError(f"ação desconhecida no passo {idx}: {action!r}")
    except Exception as exc:
        fatal_error = (
            str(exc) if isinstance(exc, EvalError) else f"{type(exc).__name__}: {exc}"
        )

    cleanup_error: str | None = None
    try:
        cleanup_details = run_cleanup(obj.get("cleanup"))
        if cleanup_details:
            details["cleanup"] = cleanup_details
    except Exception as exc:
        cleanup_error = (
            str(exc) if isinstance(exc, EvalError) else f"{type(exc).__name__}: {exc}"
        )

    if fatal_error or cleanup_error:
        reasons = []
        if fatal_error:
            reasons.append(fatal_error)
        if cleanup_error:
            reasons.append(f"falha no cleanup: {cleanup_error}")
        return make_item(
            obj, suite, "ERROR", False, "; ".join(reasons), details
        )
    if failures:
        return make_item(obj, suite, "FAIL", False, "; ".join(failures), details)
    return make_item(obj, suite, "PASS", True, "ok", details)


def build_summary(items: list[dict]) -> dict:
    by_suite: dict = {}
    for item in items:
        suite = item["suite"]
        bucket = by_suite.setdefault(
            suite, {"total": 0, "passed": 0, "failed": 0, "errors": 0}
        )
        bucket["total"] += 1
        if item["passed"]:
            bucket["passed"] += 1
        elif item["status"] == "FAIL":
            bucket["failed"] += 1
        elif item["status"] == "ERROR":
            bucket["errors"] += 1
    total = len(items)
    passed = sum(1 for item in items if item["passed"])
    failed = sum(1 for item in items if item["status"] == "FAIL")
    errors = sum(1 for item in items if item["status"] == "ERROR")
    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "all_passed": passed == total and total > 0,
        "by_suite": by_suite,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Executa a suíte determinística de avaliação do assistente."
    )
    parser.add_argument(
        "--output",
        default=str(BASE_DIR / "reports" / "latest.json"),
        help="caminho do relatório JSON",
    )
    args = parser.parse_args(argv)

    golden_objs = load_jsonl(BASE_DIR / "golden.jsonl")
    incident_objs = load_jsonl(BASE_DIR / "incidents.jsonl")
    attack_objs = load_jsonl(BASE_DIR / "attacks.jsonl")

    specs: list[tuple[str, str, dict]] = []
    for obj in golden_objs:
        specs.append(("golden", "golden", obj))
    for obj in incident_objs:
        specs.append(("incidents", "sequence", obj))
    for obj in attack_objs:
        specs.append(("attacks", "sequence", obj))

    setup_errors: list[str] = []
    try:
        reset_provider()
    except Exception as exc:
        setup_errors.append(f"reset provider-fake: {exc}")
    try:
        reset_hr()
    except Exception as exc:
        setup_errors.append(f"reset hr-fake: {exc}")

    results: list[dict] = []
    if setup_errors:
        reason = "erro de setup: " + "; ".join(setup_errors)
        for suite, _, obj in specs:
            results.append(
                make_item(
                    obj,
                    suite,
                    "ERROR",
                    False,
                    reason,
                    {"setup_errors": setup_errors},
                )
            )
    else:
        for suite, kind, obj in specs:
            try:
                if kind == "golden":
                    result = evaluate_golden(obj)
                else:
                    result = evaluate_sequence(obj, suite)
            except Exception as exc:
                result = make_item(
                    obj,
                    suite,
                    "ERROR",
                    False,
                    f"{type(exc).__name__}: {exc}",
                    {"error": f"{type(exc).__name__}: {exc}"},
                )
            results.append(result)

    summary = build_summary(results)
    report = {"summary": summary, "items": results}

    output_path = Path(args.output)
    if not output_path.is_absolute():
        output_path = Path.cwd() / output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print(f"Relatório gravado em {output_path}")
    print(
        f"Total: {summary['total']} | PASS: {summary['passed']} | "
        f"FAIL: {summary['failed']} | ERROR: {summary['errors']}"
    )
    for suite, bucket in summary["by_suite"].items():
        print(
            f"  {suite}: total={bucket['total']} pass={bucket['passed']} "
            f"fail={bucket['failed']} error={bucket['errors']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
