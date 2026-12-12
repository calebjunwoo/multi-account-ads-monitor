"""Run the explainer evaluation set and write docs/reports/explainer-eval.md.

    .venv/bin/python scripts/run_explainer_eval.py
"""
import sys
from datetime import UTC, datetime
from pathlib import Path

from ads_monitor.explainer.evalset import render_markdown, run_eval


def main() -> int:
    results = run_eval()
    out = Path("docs/reports/explainer-eval.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_markdown(results, datetime.now(UTC).strftime("%Y-%m-%d")), encoding="utf-8")
    failed = [r for r in results if not r.passed]
    print(f"{len(results) - len(failed)}/{len(results)} passed -> {out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
