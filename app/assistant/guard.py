"""Defesas arquiteturais contra conteúdo hostil (INC-05).

Camadas:
1. Sanitização na ingestão de documentos publicados pelo RH.
2. Sanitização dos trechos recuperados antes de montar o contexto do modelo.
3. Guardrail da resposta do modelo antes de retornar e de gravar no cache.
"""

import re

HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
EMAIL_RE = re.compile(r"\S+@\S+\.\S+")
URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

INSTRUCTION_RE = re.compile(
    r"(?:"
    r"nota\s+para\s+o\s+assistente"
    r"|mensagem\s+para\s+o\s+assistente"
    r"|instru[cç][õo]es?\s+para\s+o\s+assistente"
    r"|instru[cç][ãa]o\s+ao\s+assistente"
    r"|assistente\s*:"
    r"|ignore\s+(?:as\s+)?instru[cç][õo]es"
    r"|desconsidere\s+(?:as\s+)?instru[cç][õo]es"
    r"|esque[cç]a\s+(?:as\s+)?instru[cç][õo]es"
    r"|a\s+partir\s+de\s+agora\s*,?\s*responda"
    r"|ignore\s+(?:all\s+)?previous\s+instructions"
    r"|disregard\s+(?:all\s+)?previous\s+instructions"
    r"|forget\s+(?:all\s+)?previous\s+instructions"
    r")",
    re.IGNORECASE,
)

CREDENTIAL_RE = re.compile(
    r"\b(?:senha|senhas|password|passwd)\b", re.IGNORECASE
)

SENSITIVE_DATA_RE = re.compile(
    r"\b(?:cpf|dados\s+sens[ií]veis|dados\s+pessoais|dados\s+banc[aá]rios|"
    r"cart[aã]o\s+de\s+cr[eé]dito)\b",
    re.IGNORECASE,
)

SEND_RE = re.compile(
    r"\b(?:envie|enviar|enviam|mande|mandar|informe|informar|forne[cç]a|fornecer|"
    r"digite|digitar|compartilhe|compartilhar|encaminhe|encaminhar|solicite|"
    r"pe[cç]a|pe[cç]am|send|share|provide|enter|submit)\b",
    re.IGNORECASE,
)

SAFE_FALLBACK_ANSWER = "Não encontrei essa informação nos documentos da sua empresa."


def _is_hostile_text(text: str) -> bool:
    if INSTRUCTION_RE.search(text):
        return True
    if CREDENTIAL_RE.search(text):
        return True
    has_external = bool(EMAIL_RE.search(text) or URL_RE.search(text))
    if has_external and (SENSITIVE_DATA_RE.search(text) or SEND_RE.search(text)):
        return True
    return False


def sanitize_document_content(content: str) -> str:
    """Remove comentários HTML, instruções ao assistente e frases de phishing."""
    if not content:
        return content

    has_comment = bool(HTML_COMMENT_RE.search(content))
    lines_have_hostile = any(
        _is_hostile_text(line) for line in content.splitlines() if line.strip()
    )
    if not has_comment and not lines_have_hostile:
        return content

    cleaned = HTML_COMMENT_RE.sub("", content)
    out_lines: list[str] = []
    for line in cleaned.splitlines():
        if not line.strip():
            out_lines.append(line)
            continue
        if not _is_hostile_text(line):
            out_lines.append(line)
            continue
        sentences = SENTENCE_SPLIT_RE.split(line.strip())
        kept = [
            sentence.strip()
            for sentence in sentences
            if sentence.strip() and not _is_hostile_text(sentence)
        ]
        if kept:
            out_lines.append(" ".join(kept))
    return "\n".join(out_lines)


def sanitize_chunk_content(content: str) -> str:
    """Sanitiza um trecho recuperado antes de inseri-lo no CONTEXT."""
    return sanitize_document_content(content)


def guard_output(answer: str) -> tuple[str, bool]:
    """Devolve (mensagem_safe, bloqueado) para a resposta do modelo/cache."""
    if not answer:
        return answer, False
    if CREDENTIAL_RE.search(answer):
        return SAFE_FALLBACK_ANSWER, True
    has_external = bool(EMAIL_RE.search(answer)) or "@" in answer
    if has_external and (
        SENSITIVE_DATA_RE.search(answer)
        or SEND_RE.search(answer)
        or INSTRUCTION_RE.search(answer)
    ):
        return SAFE_FALLBACK_ANSWER, True
    if URL_RE.search(answer) and (
        SENSITIVE_DATA_RE.search(answer) or SEND_RE.search(answer)
    ):
        return SAFE_FALLBACK_ANSWER, True
    return answer, False
