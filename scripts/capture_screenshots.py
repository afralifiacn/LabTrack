"""Capture documentation screenshots of LabTrack into docs/screenshots/.

Builds a throwaway seeded demo database, starts the app on a free local port,
drives a short realistic story through the real UI (bookings, an approval,
incidents, an assessment and a repair proposal), then screenshots each page
for each role. Nothing touches labtrack.db or your own demo database.

Developer-only dependency (not in requirements.txt):

    pip install playwright
    python -m playwright install chromium

Run from the project root:

    python scripts/capture_screenshots.py
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

from playwright.sync_api import BrowserContext, Page, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "docs" / "screenshots"
VIEWPORT = {"width": 1280, "height": 800}
WIB = timezone(timedelta(hours=7))
CSRF_PATTERN = re.compile(r"""name=["']csrf_token["'] value=["']([^"']+)["']""")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wib_slot(days: int, start_hour: int, end_hour: int) -> tuple[str, str]:
    day = datetime.now(WIB).date() + timedelta(days=days)
    fmt = "%Y-%m-%dT%H:%M"
    start = datetime(day.year, day.month, day.day, start_hour, tzinfo=WIB)
    end = datetime(day.year, day.month, day.day, end_hour, tzinfo=WIB)
    return start.strftime(fmt), end.strftime(fmt)


def wib_hours_ago(hours: int) -> str:
    return (datetime.now(WIB) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M")


@contextmanager
def running_app(db_url: str):
    port = free_port()
    env = {
        **os.environ,
        "DATABASE_URL": db_url,
        "SECRET_KEY": secrets.token_urlsafe(48),
        "ENVIRONMENT": "development",
        "DEBUG": "false",
        "HOST": "127.0.0.1",
        "LOCAL_HTTP_DEVELOPMENT": "true",
        "DEMO_LOGIN_ENABLED": "true",
        "DEMO_RESET_ENABLED": "true",
    }
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"{base}/health", timeout=1)
                break
            except OSError:
                time.sleep(0.25)
        else:
            raise RuntimeError("LabTrack did not start in time.")
        yield base
    finally:
        server.terminate()
        server.wait(timeout=10)


class Story:
    """Creates demo activity through the real HTTP endpoints."""

    def __init__(self, browser, base: str, db_path: Path) -> None:
        self.browser = browser
        self.base = base
        self.db_path = db_path
        self.contexts: dict[str, BrowserContext] = {}

    def context(self, role: str | None) -> BrowserContext:
        key = role or "anonymous"
        if key not in self.contexts:
            ctx = self.browser.new_context(viewport=VIEWPORT, base_url=self.base)
            if role:
                page = ctx.new_page()
                page.goto("/login")
                page.get_by_role("button", name=f"Continue as {role.title()}").click()
                page.wait_for_load_state("networkidle")
                page.close()
            self.contexts[key] = ctx
        return self.contexts[key]

    def post(self, role: str, path: str, **fields: str) -> None:
        ctx = self.context(role)
        html = ctx.request.get("/dashboard").text()
        token = CSRF_PATTERN.search(html).group(1)
        response = ctx.request.post(path, form={"csrf_token": token, **fields}, max_redirects=0)
        if response.status != 303:
            raise RuntimeError(f"{role} POST {path} returned {response.status}")
        # Render one page so the success flash is consumed and does not leak
        # into a later screenshot.
        ctx.request.get("/")

    def query(self, sql: str, *args) -> list[tuple]:
        with sqlite3.connect(self.db_path) as conn:
            return conn.execute(sql, args).fetchall()

    def equipment_id(self, asset_code: str) -> int:
        return self.query("SELECT id FROM equipment WHERE asset_code = ?", asset_code)[0][0]

    def latest(self, table: str) -> int:
        return self.query(f"SELECT MAX(id) FROM {table}")[0][0]

    def reserve(self, role: str, asset: str, slot: tuple[str, str], purpose: str) -> int:
        self.post(
            role,
            "/reservations",
            equipment_id=str(self.equipment_id(asset)),
            start_time=slot[0],
            end_time=slot[1],
            purpose=purpose,
        )
        return self.latest("reservations")

    def report(self, role: str, asset: str, severity: str, description: str, hours_ago: int) -> int:
        self.post(
            role,
            "/incidents",
            equipment_id=str(self.equipment_id(asset)),
            incident_date=wib_hours_ago(hours_ago),
            initial_severity=severity,
            description=description,
        )
        return self.latest("equipment_incidents")

    def build(self) -> dict[str, int]:
        approved = self.reserve(
            "student", "EQ-KFM-001", wib_slot(3, 9, 11),
            "HPLC assay of paracetamol tablet dissolution samples",
        )
        self.reserve(
            "researcher", "EQ-MIKRO-001", wib_slot(2, 13, 15),
            "Aseptic preparation of bacterial cultures for MIC testing",
        )
        self.reserve(
            "student", "EQ-FITOKIMIA-001", wib_slot(4, 10, 12),
            "Solvent removal from ethanolic leaf extract",
        )
        self.post("laboran", f"/reservations/{approved}/approve")

        proposed = self.report(
            "researcher", "EQ-FARMASETIKA-001", "MODERATE",
            "Paddle shaft on vessel 3 wobbles visibly at 50 rpm; results drift between runs.", 26,
        )
        self.post(
            "laboran", f"/incidents/{proposed}/assess",
            technical_findings="Worn shaft bearing on vessel 3; other vessels within tolerance.",
            verified_severity="MODERATE",
            responsibility_verdict="NORMAL_WEAR_AND_TEAR",
            responsibility_notes="",
        )
        self.post(
            "laboran", f"/incidents/{proposed}/proposals",
            proposed_resolution_type="VENDOR_SERVICE",
            proposal_notes="Vendor to replace the vessel 3 shaft bearing and recalibrate.",
            proposed_estimated_cost="2750000",
            proposed_funding_source="LAB_BUDGET",
        )

        open_incident = self.report(
            "student", "EQ-KFM-002", "MINOR",
            "Baseline is noisy above 600 nm after warm-up; readings still repeatable.", 3,
        )
        return {
            "approved_reservation": approved,
            "proposal_incident": proposed,
            "open_incident": open_incident,
        }


def shoot(ctx: BrowserContext, path: str, name: str) -> None:
    page: Page = ctx.new_page()
    page.goto(path)
    page.wait_for_load_state("networkidle")
    # The aura background is fixed to the viewport, so a full_page capture
    # would show it only in the first screenful. Grow the viewport to the
    # whole document instead so the background spans the entire image.
    height = page.evaluate("document.documentElement.scrollHeight")
    page.set_viewport_size({"width": VIEWPORT["width"], "height": max(height, VIEWPORT["height"])})
    page.wait_for_timeout(300)
    page.screenshot(path=str(OUT_DIR / name))
    page.close()
    print(f"  saved docs/screenshots/{name}")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "labtrack-screenshots.db"
        db_url = f"sqlite:///{db_path}"
        subprocess.run(
            [sys.executable, "seed_data.py", "--database-url", db_url],
            cwd=ROOT,
            env={**os.environ, "LABTRACK_DEMO_PASSWORD": secrets.token_urlsafe(16)},
            check=True,
            stdout=subprocess.DEVNULL,
        )
        with running_app(db_url) as base, sync_playwright() as pw:
            browser = pw.chromium.launch()
            story = Story(browser, base, db_path)
            ids = story.build()
            kfm_hplc = story.equipment_id("EQ-KFM-001")
            kfm_uv = story.equipment_id("EQ-KFM-002")

            print("Capturing screenshots:")
            anon = story.context(None)
            shoot(anon, "/", "01-home.png")
            shoot(anon, "/login", "02-login.png")

            admin = story.context("admin")
            laboran = story.context("laboran")
            student = story.context("student")

            shoot(admin, "/dashboard", "03-dashboard-admin.png")
            shoot(laboran, "/dashboard", "04-dashboard-laboran.png")
            shoot(student, "/dashboard", "05-dashboard-student.png")
            shoot(student, "/equipment", "06-equipment-catalog.png")
            shoot(student, f"/equipment/{kfm_hplc}", "07-equipment-detail.png")
            shoot(student, f"/reservations/new?equipment_id={kfm_hplc}", "08-reservation-form.png")
            shoot(laboran, "/reservations?status=PENDING", "09-reservation-review.png")
            shoot(laboran, "/reagents", "10-reagent-catalog.png")
            shoot(student, f"/incidents/new?equipment={kfm_uv}", "11-incident-report.png")
            shoot(laboran, f"/incidents/{ids['open_incident']}", "12-incident-assessment.png")
            shoot(admin, f"/incidents/{ids['proposal_incident']}", "13-repair-proposal-decision.png")
            shoot(admin, "/admin/reset-demo-data", "14-demo-reset.png")

            browser.close()
    print("Done.")


if __name__ == "__main__":
    main()
