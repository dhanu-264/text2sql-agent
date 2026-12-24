"""Browser end-to-end smoke test (Playwright + Chromium) against the full stack: nginx -> API (DEMO mode) -> Postgres/Redis.

    pip install playwright && playwright install chromium
    LLM_PROVIDER=simulated  (docker compose up -d --build) ; python scripts/e2e_smoke.py [http://127.0.0.1:8080]

Needs a freshly started API (empty cache) so the first question is a cache MISS. Writes screenshots to e2e-screenshots/.
Fails on any console error, which also catches Content-Security-Policy violations.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("BASE_URL", "http://127.0.0.1:8080")).rstrip("/")
SHOTS = Path(__file__).resolve().parent.parent / "e2e-screenshots"
SHOTS.mkdir(exist_ok=True)
DONE = "[data-testid=step-complete][data-status=done], [data-testid=step-complete][data-status=failed]"
passed: list[str] = []
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def month_key(label: str) -> tuple[int, int]:
    m, y = label.split()
    return int(y), MONTHS.index(m)


def ok(msg: str) -> None:
    passed.append(msg)
    print(f"  PASS  {msg}")


def submit(page: Page):
    return page.get_by_role("form", name="Ask a question").get_by_role("button", name="Ask")


def ask(page: Page, chip_text: str) -> None:
    page.locator('ul[aria-label="Example questions"] button', has_text=chip_text).first.click()
    submit(page).click()
    page.wait_for_selector(DONE, timeout=20_000)


def status(page: Page, step: str) -> str:
    return page.locator(f"[data-testid=step-{step}]").get_attribute("data-status") or ""


def main() -> int:
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
        page = ctx.new_page()
        page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type in ("error",) else None)
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

        print("== load")
        page.goto(BASE)
        expect(page).to_have_title("Text-to-SQL Analytics Agent")
        expect(page.get_by_test_id("demo-badge")).to_be_visible()
        expect(page.get_by_test_id("health")).to_have_attribute("data-status", "ok")
        chips = page.locator('ul[aria-label="Example questions"] button')
        assert chips.count() == 10, chips.count()
        ok("page loads through nginx; DEMO badge, healthy status and 10 example chips are shown")

        print("== first-try success -> line chart")
        chips.first.click()
        expect(page.locator("#question")).not_to_have_value("")
        submit(page).click()
        page.wait_for_selector("[data-testid=step-sql_generation][data-status=running]", timeout=10_000)
        assert status(page, "cache_check") == "done" and status(page, "sql_execution") == "pending"
        ok("stepper shows live progress: cache check done, SQL generation running, execution still pending")
        expect(page.get_by_role("button", name="Stop")).to_be_visible()
        page.wait_for_selector(DONE, timeout=20_000)
        assert [status(page, s) for s in ("cache_check", "schema_retrieval", "sql_generation", "ast_validation", "sql_execution", "chart_spec", "complete")] == ["done"] * 7
        assert status(page, "retry") == "skipped"
        ok("all pipeline steps finish; retry is skipped when nothing failed")
        clipped = page.evaluate("""() => [...document.querySelectorAll('[data-testid^=step-] .break-words')]
            .filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.textContent)""")
        assert not clipped, f"step labels are clipped: {clipped}"
        ok("every pipeline step label is fully visible (not truncated)")
        chart = page.get_by_test_id("chart")
        expect(chart).to_have_attribute("data-chart-type", "line")
        expect(chart.locator("svg.recharts-surface[role=application]")).to_be_visible()
        assert chart.locator(".recharts-line-curve").count() >= 1
        box = chart.locator("svg.recharts-surface[role=application]").bounding_box()
        assert box and box["width"] > 300 and box["height"] > 200, box
        ok("interactive line chart is drawn with real dimensions")
        chart.locator(".recharts-line-dots circle").first.hover()
        expect(page.locator(".recharts-tooltip-wrapper")).to_be_visible()
        ok("hovering a data point shows the tooltip")
        expect(page.get_by_test_id("insight")).to_be_visible()
        badge = page.get_by_test_id("cache-badge")
        expect(badge).to_contain_text("Live · cache miss")
        ok("insight callout and a 'Live · cache miss' latency badge are shown")
        page.wait_for_timeout(350); page.screenshot(path=str(SHOTS / "01-light-line-chart.png"), full_page=True)

        print("== table toggle, sorting, CSV")
        page.get_by_role("button", name="table", exact=True).click()
        table = page.get_by_test_id("data-table")
        expect(table).to_be_visible()
        assert table.locator("tbody tr").count() >= 10
        header = table.locator("th", has_text="signups")
        header.get_by_role("button").click()
        expect(header).to_have_attribute("aria-sort", "ascending")
        header.get_by_role("button").click()
        expect(header).to_have_attribute("aria-sort", "descending")
        with page.expect_download() as dl:
            page.get_by_role("button", name="Download CSV").click()
        csv = Path(dl.value.path()).read_text(encoding="utf-8-sig")
        assert csv.splitlines()[0] == "month,signups,mom_pct" and len(csv.splitlines()) > 10, csv[:80]
        ok("table view with sortable headers; CSV download has the right header and rows")
        page.get_by_role("button", name="chart", exact=True).click()
        expect(page.get_by_test_id("chart")).to_be_visible()

        print("== SQL viewer")
        viewer = page.get_by_test_id("sql-viewer")
        toggle = viewer.get_by_role("button", name=re.compile("^SQL"))
        expect(toggle).to_have_attribute("aria-expanded", "false")
        toggle.click()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        assert viewer.locator(".sql-keyword").count() > 5 and viewer.locator(".sql-function").count() >= 1
        sql_text = viewer.locator("pre").inner_text()
        viewer.get_by_role("button", name="Copy SQL").click()
        expect(viewer.get_by_text("Copied")).to_be_visible()
        assert page.evaluate("navigator.clipboard.readText()") == sql_text
        assert re.search(r"LIMIT 500\s*$", sql_text.strip()), sql_text[-60:]
        assert sql_text.count("\n") >= 4, "SQL should be pretty-printed over several lines"
        ok("SQL expands, is syntax-highlighted, copies exactly, and shows the guardrail-enforced LIMIT 500")
        page.wait_for_timeout(350); page.screenshot(path=str(SHOTS / "02-sql-expanded.png"), full_page=True)

        print("== self-correction (database error -> retry)")
        ask(page, "support tickets were created")
        assert status(page, "retry") == "done"
        expect(page.get_by_test_id("step-retry")).to_contain_text("1 retry")
        trace = page.get_by_test_id("retry-trace")
        expect(trace.get_by_role("button", name=re.compile("^Self-correction"))).to_have_attribute("aria-expanded", "true")
        a1, a2 = trace.get_by_test_id("attempt-1"), trace.get_by_test_id("attempt-2")
        expect(a1).to_have_attribute("data-outcome", "db_error")
        expect(a1).to_contain_text('column "nonexistent_column" does not exist')
        expect(a1).to_contain_text("sent back to the model")
        expect(a2).to_have_attribute("data-outcome", "ok")
        ok("retry trace opens automatically: attempt 1 = real PostgreSQL error, attempt 2 = executed")
        ticks = [t.strip() for t in page.locator("[data-testid=chart] .recharts-xAxis-tick-labels .recharts-cartesian-axis-tick-value").all_text_contents() if t.strip()]
        keys = [month_key(t) for t in ticks]
        assert len(keys) >= 6 and keys == sorted(keys), f"x-axis is not chronological: {ticks}"
        ok("a time-series chart is plotted chronologically even though the SQL had no ORDER BY")
        page.wait_for_timeout(350); page.screenshot(path=str(SHOTS / "03-retry-trace.png"), full_page=True)

        print("== cache hit")
        ask(page, "month-over-month")
        expect(page.get_by_test_id("cache-badge")).to_contain_text("Cache hit")
        expect(page.get_by_test_id("stats")).to_contain_text("exact match")
        assert [status(page, s) for s in ("schema_retrieval", "sql_generation", "ast_validation", "sql_execution", "chart_spec")] == ["skipped"] * 5
        expect(page.get_by_test_id("chart")).to_be_visible()
        ok("re-asking is a cache hit: green badge, 'exact match', LLM/DB steps skipped, chart still rendered")
        page.wait_for_timeout(350); page.screenshot(path=str(SHOTS / "04-cache-hit.png"), full_page=True)

        print("== bar chart")
        ask(page, "share of total paid")
        expect(page.get_by_test_id("chart")).to_have_attribute("data-chart-type", "bar")
        assert page.locator(".recharts-bar-rectangle").count() >= 3
        ok("bar chart renders for a categorical result")

        print("== refusal and guardrail block")
        ask(page, "password hashes")
        expect(page.get_by_test_id("refused-card")).to_be_visible()
        assert page.get_by_test_id("chart").count() == 0 and status(page, "sql_execution") == "skipped"
        ok("a refused request shows the declined card; nothing executed")
        ask(page, "drop the events table")
        expect(page.get_by_test_id("failed-card")).to_be_visible()
        expect(page.get_by_test_id("failed-card")).to_contain_text("stopped by the SQL guardrail")
        outcomes = [page.get_by_test_id(f"attempt-{i}").get_attribute("data-outcome") for i in range(1, 5)]
        assert outcomes == ["blocked"] * 4, outcomes
        expect(page.get_by_test_id("attempt-1")).to_contain_text("multiple_statements")
        ok("a stacked-query attack is blocked on all 4 attempts; violation code shown; run marked failed")
        page.wait_for_timeout(350); page.screenshot(path=str(SHOTS / "05-guardrail-blocked.png"), full_page=True)

        print("== cancel")
        # The demo finishes in <1 s, so hold this one request open (never answered) to make Stop deterministic.
        page.route("**/api/query/stream", lambda route: None)
        page.locator("#question").fill("Break down active subscriptions by plan and by billing cycle.")
        submit(page).click()
        page.get_by_role("button", name="Stop").click()
        expect(page.get_by_test_id("cancelled-card")).to_be_visible()
        expect(submit(page)).to_be_enabled()
        page.unroute("**/api/query/stream")
        ok("Stop cancels an in-flight request and re-enables the form")

        print("== input validation")
        page.locator("#question").fill("hi")
        expect(submit(page)).to_be_disabled()
        ok("questions shorter than 3 characters cannot be submitted")

        print("== dark mode")
        page.get_by_role("button", name="Switch to dark theme").click()
        assert page.evaluate("document.documentElement.classList.contains('dark')")
        lum = page.evaluate("""() => {  // colour-format-agnostic (Tailwind v4 emits oklch()): rasterise the colour and measure it
            const c = document.createElement('canvas'); c.width = c.height = 1
            const x = c.getContext('2d'); x.fillStyle = getComputedStyle(document.body).backgroundColor; x.fillRect(0, 0, 1, 1)
            const d = x.getImageData(0, 0, 1, 1).data; return 0.2126 * d[0] + 0.7152 * d[1] + 0.0722 * d[2] }""")
        assert lum < 40, f"page background is not dark (luminance {lum})"
        ask(page, "month-over-month")
        page.wait_for_timeout(350); page.screenshot(path=str(SHOTS / "06-dark.png"), full_page=True)
        page.reload()
        assert page.evaluate("document.documentElement.classList.contains('dark')")
        ok("dark theme applies, charts render in it, and the choice persists across reload")

        print("== benchmark tab")
        page.get_by_role("navigation", name="Sections").get_by_role("button", name="Benchmark").click()
        expect(page.get_by_test_id("benchmark-simulated")).to_be_visible()
        expect(page.get_by_test_id("benchmark")).to_contain_text("Execution accuracy")
        expect(page.get_by_test_id("benchmark")).to_contain_text("27/50")
        expect(page.get_by_test_id("benchmark")).to_contain_text("37/50")
        expect(page.locator("[data-testid=benchmark] svg.recharts-surface[role=application]")).to_be_visible()
        ok("benchmark tab shows the report with a clear SIMULATED warning and the by-difficulty chart")
        page.wait_for_timeout(350); page.screenshot(path=str(SHOTS / "07-benchmark-dark.png"), full_page=True)

        print("== mobile layout")
        m = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
        mp = m.new_page()
        mp.on("console", lambda msg: errors.append(f"mobile console.{msg.type}: {msg.text}") if msg.type == "error" else None)
        mp.goto(BASE)
        ask(mp, "month-over-month")
        overflow = mp.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert overflow <= 1, f"horizontal overflow of {overflow}px on mobile"
        mp.wait_for_timeout(350); mp.screenshot(path=str(SHOTS / "08-mobile.png"), full_page=True)
        ok("no horizontal overflow at 390px wide")

        browser.close()

    assert not errors, "browser errors:\n  " + "\n  ".join(errors)
    ok("zero console errors / CSP violations across the whole session")
    print(f"\n{len(passed)} checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
