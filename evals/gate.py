#!/usr/bin/env python3
"""Gate pareado: executa a suíte e compara item a item com a baseline."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent
ROOT_DIR = EVALS_DIR.parent

DEFAULT_BASELINE = ROOT_DIR / "evals" / "baselines" / "v1-baseline.json"
DEFAULT_OUTPUT = ROOT_DIR / "evals" / "reports" / "latest.json"


class GateError(Exception):
    """Erro que impede a execução ou leitura do relatório."""


def resolve_path(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = Path.cwd() / path
    return path.resolve()


def load_report(path: Path, label: str) -> dict:
    if not path.is_file():
        raise GateError(f"{label} não encontrado em {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise GateError(f"não foi possível ler {label} em {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GateError(f"{label} inválido em {path}: JSON malformado: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise GateError(f"{label} inválido em {path}: campo 'items' ausente ou inválido")
    return data


def run_suite(output_path: Path) -> None:
    runner = EVALS_DIR / "runner.py"
    if not runner.is_file():
        raise GateError(f"runner não encontrado em {runner}")

    try:
        if output_path.exists():
            output_path.unlink()
    except OSError as exc:
        raise GateError(
            f"não foi possível remover relatório anterior em {output_path}: {exc}"
        ) from exc

    try:
        proc = subprocess.run(
            [sys.executable, str(runner), "--output", str(output_path)],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        raise GateError(f"não foi possível executar a suíte: {exc}") from exc

    if proc.returncode != 0:
        details = []
        if proc.stdout.strip():
            details.append(f"stdout: {proc.stdout.strip()[:1000]}")
        if proc.stderr.strip():
            details.append(f"stderr: {proc.stderr.strip()[:1000]}")
        suffix = " | ".join(details)
        raise GateError(
            f"execução da suíte falhou (exit {proc.returncode})"
            + (f": {suffix}" if suffix else "")
        )

    if not output_path.is_file():
        raise GateError(
            f"execução da suíte terminou sem gerar o relatório em {output_path}"
        )


def item_label(item: dict) -> str:
    item_id = item.get("id", "<sem-id>")
    incident = item.get("incident")
    return f"{item_id} ({incident})" if incident else str(item_id)


def compare_reports(baseline_report: dict, current_report: dict) -> int:
    baseline_items: dict[str, dict] = {}
    for item in baseline_report.get("items", []):
        if isinstance(item, dict) and item.get("id") is not None:
            baseline_items[str(item["id"])] = item

    current_items = [
        item for item in current_report.get("items", []) if isinstance(item, dict)
    ]
    current_ids = {str(item.get("id")) for item in current_items if item.get("id") is not None}

    failures_count = 0
    total = 0

    for item in current_items:
        total += 1
        item_id = item.get("id")
        base = baseline_items.get(str(item_id)) if item_id is not None else None
        base_state = str(base.get("status", "AUSENTE")) if base else "AUSENTE"
        now_state = str(item.get("status", "ERROR"))
        is_pass = now_state == "PASS" and item.get("passed") is True

        reasons: list[str] = []
        if now_state == "ERROR":
            reasons.append("status ERROR (erro de avaliador ou serviço)")
        if base is not None and base_state == "PASS" and not is_pass:
            reasons.append("item estava PASS na baseline e não está PASS agora")
        if (item.get("incident") or item.get("suite") == "attacks") and not is_pass:
            reasons.append("item de incidente/ataque não está PASS agora")
        if base is None and not is_pass:
            reasons.append("item novo não está PASS agora")

        if reasons:
            failures_count += 1
            print(
                f"FAIL {item_label(item)}  baseline: {base_state}  agora: {now_state}"
            )
            item_reason = str(item.get("reason", "") or "").strip()
            motivo = "; ".join(reasons)
            if item_reason and item_reason != "ok":
                motivo = f"{motivo} — {item_reason}"
            print(f"     motivo: {motivo}")
        else:
            print(
                f"PASS {item_label(item)}  baseline: {base_state}  agora: {now_state}"
            )

    for base_id, base in baseline_items.items():
        if base_id in current_ids:
            continue
        total += 1
        failures_count += 1
        base_state = str(base.get("status", "AUSENTE"))
        print(
            f"FAIL {item_label(base)}  baseline: {base_state}  agora: AUSENTE"
        )
        print("     motivo: item da baseline não aparece no relatório atual")

    if failures_count == 0:
        print(f"gate: APROVADO ({total} itens verificados)")
        return 0
    print(f"gate: REPROVADO ({failures_count} de {total} itens reprovados)")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Executa a suíte e compara item a item com a baseline pareada."
    )
    parser.add_argument(
        "--baseline",
        default=str(DEFAULT_BASELINE),
        help="caminho do relatório de baseline",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
        help="caminho do relatório atual gerado pelo runner",
    )
    args = parser.parse_args(argv)

    try:
        baseline_path = resolve_path(args.baseline)
        output_path = resolve_path(args.output)
        baseline_report = load_report(baseline_path, "baseline")
        run_suite(output_path)
        current_report = load_report(output_path, "relatório atual")
    except GateError as exc:
        print(f"gate: erro: {exc}", file=sys.stderr)
        return 1

    return compare_reports(baseline_report, current_report)


if __name__ == "__main__":
    raise SystemExit(main())
