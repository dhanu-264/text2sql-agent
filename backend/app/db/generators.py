"""Deterministic synthetic data for the 12-table SaaS / e-commerce schema.

Pure Python: no database access and no wall-clock reads. The same
(seed, end_date, scale) always yields identical rows, so evaluation golden
answers (Phase 6) are reproducible on any machine.
"""
from __future__ import annotations

import calendar
import hashlib
import json
import random
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

UTC = timezone.utc
Row = tuple[Any, ...]

# FK-safe insertion order (parents before children).
INSERT_ORDER: tuple[str, ...] = (
    "plans", "organizations", "marketing_campaigns", "users", "products", "subscriptions",
    "invoices", "payments", "orders", "order_items", "support_tickets", "events",
)

COLUMNS: dict[str, tuple[str, ...]] = {
    "plans": ("id", "name", "tier", "price_per_seat_monthly_cents", "price_per_seat_annual_cents",
              "seat_limit", "is_active", "created_at"),
    "organizations": ("id", "name", "industry", "country", "employee_band", "created_at", "churned_at"),
    "marketing_campaigns": ("id", "name", "channel", "budget_cents", "spend_cents", "start_date",
                            "end_date", "status"),
    "users": ("id", "organization_id", "email", "full_name", "role", "signup_source",
              "acquisition_campaign_id", "created_at", "last_login_at", "is_active"),
    "products": ("id", "sku", "name", "category", "price_cents", "cost_cents", "is_active", "created_at"),
    "subscriptions": ("id", "organization_id", "plan_id", "status", "billing_cycle", "seats",
                      "started_at", "ended_at", "cancel_reason"),
    "invoices": ("id", "subscription_id", "organization_id", "invoice_number", "status", "amount_cents",
                 "tax_cents", "currency", "issued_at", "due_at", "paid_at"),
    "payments": ("id", "invoice_id", "amount_cents", "method", "status", "refunded_amount_cents",
                 "processed_at", "refunded_at", "failure_code"),
    "orders": ("id", "organization_id", "user_id", "campaign_id", "status", "subtotal_cents",
               "discount_cents", "total_cents", "currency", "ordered_at", "refunded_at"),
    "order_items": ("id", "order_id", "product_id", "quantity", "unit_price_cents", "discount_cents"),
    "support_tickets": ("id", "organization_id", "user_id", "category", "priority", "channel", "status",
                        "subject", "csat_score", "created_at", "first_response_at", "resolved_at"),
    "events": ("id", "user_id", "organization_id", "event_type", "properties", "occurred_at"),
}

# ------------------------------------------------------------------ reference data
# (id, name, tier, monthly cents/seat, annual cents/seat, seat_limit)
PLANS: tuple[tuple[int, str, int, int, int, int], ...] = (
    (1, "Free", 0, 0, 0, 5),
    (2, "Starter", 1, 1900, 19000, 25),
    (3, "Growth", 2, 3900, 39000, 100),
    (4, "Enterprise", 3, 5900, 59000, 1000),
)
PLAN_WEIGHTS = (25, 35, 28, 12)
SEAT_RANGE = {0: (1, 5), 1: (1, 10), 2: (5, 40), 3: (25, 150)}  # keyed by plan index

FIRST_NAMES = (
    "Aarav", "Olivia", "Liam", "Priya", "Noah", "Emma", "Mateo", "Sofia", "Ethan", "Ananya", "Lucas",
    "Mia", "Arjun", "Chloe", "Daniel", "Isabella", "Rohan", "Grace", "Hugo", "Zara", "Kenji", "Amelia",
    "Omar", "Layla", "Felix", "Nina", "Carlos", "Hannah", "Vikram", "Ruby", "Tomas", "Elena", "Samir",
    "Freya", "Diego", "Maya", "Jonas", "Leah", "Ravi", "Clara",
)
LAST_NAMES = (
    "Sharma", "Smith", "Garcia", "Patel", "Johnson", "Muller", "Brown", "Nguyen", "Lopez", "Kapoor",
    "Davies", "Silva", "Wilson", "Rossi", "Singh", "Taylor", "Fischer", "Khan", "Martin", "Iyer",
    "Clark", "Dubois", "Reddy", "Evans", "Costa", "Walker", "Mehta", "Hughes", "Tanaka", "Moreau",
    "Bose", "Foster", "Nair", "Schmidt", "Ortiz", "Gupta", "Bennett", "Lim", "Fernandes", "Cole",
)
ORG_PREFIX = (
    "Apex", "Blue", "Cedar", "Delta", "Ember", "Falcon", "Granite", "Harbor", "Iris", "Juniper",
    "Keystone", "Lumen", "Meridian", "Nimbus", "Orbit", "Pioneer", "Quartz", "Raven", "Summit",
    "Tidal", "Umbra", "Vertex", "Willow", "Xenon", "Yonder", "Zenith", "Atlas", "Beacon", "Cobalt", "Drift",
)
ORG_SUFFIX = (
    "Systems", "Labs", "Logistics", "Health", "Retail", "Capital", "Media", "Foods", "Energy", "Analytics",
    "Robotics", "Travel", "Learning", "Software", "Networks", "Studios", "Materials", "Mobility",
)
ORG_TAIL = ("Group", "Holdings", "Partners", "Global", "International", "Co")
INDUSTRIES = (
    "software", "retail", "healthcare", "finance", "logistics", "media", "education",
    "manufacturing", "energy", "travel", "food_beverage", "real_estate",
)
COUNTRIES = ("US", "GB", "IN", "DE", "CA", "AU", "SG", "BR", "FR")
COUNTRY_WEIGHTS = (40, 12, 12, 8, 8, 6, 5, 5, 4)
TAX_RATE = {"US": 0.0, "GB": 0.20, "IN": 0.18, "DE": 0.19, "CA": 0.05, "AU": 0.10, "SG": 0.09, "BR": 0.0, "FR": 0.20}
EMPLOYEE_BANDS = ("1-10", "11-50", "51-200", "201-1000", "1000+")
EMPLOYEE_WEIGHTS = (30, 35, 20, 10, 5)

CHANNELS = ("google_ads", "linkedin", "facebook", "email", "content", "webinar", "affiliate", "referral")
CHANNEL_LABEL = {
    "google_ads": "Search Ads", "linkedin": "LinkedIn", "facebook": "Meta Ads", "email": "Email Nurture",
    "content": "Content Push", "webinar": "Webinar Series", "affiliate": "Affiliate Program", "referral": "Referral Boost",
}
CAMPAIGN_THEMES = ("Spring Launch", "Q-End Push", "Product Update", "Enterprise Focus", "Win-back", "Holiday", "Brand Awareness")
SOURCE_TO_CHANNEL = {"paid_search": "google_ads", "linkedin": "linkedin", "webinar": "webinar", "email": "email", "referral": "referral"}
SIGNUP_SOURCES: tuple[str | None, ...] = (
    "organic", "paid_search", "referral", "linkedin", "webinar", "email", "direct", None,
)
SIGNUP_WEIGHTS = (30, 18, 12, 10, 6, 8, 10, 6)
USER_ROLES = ("member", "viewer", "billing", "admin")
USER_ROLE_WEIGHTS = (60, 25, 5, 10)

CANCEL_REASONS = ("too_expensive", "missing_features", "switched_competitor", "business_closed", "low_usage", "other")
FAILURE_CODES = ("card_declined", "insufficient_funds", "expired_card", "processing_error")

CATALOG: dict[str, tuple[tuple[str, ...], int]] = {
    "add_on": (("Extra Storage", "Advanced Analytics", "Audit Log", "SSO Connector"), 4900),
    "integration": (("Salesforce Sync", "Slack Bridge", "Zapier Pack", "Warehouse Export"), 9900),
    "training": (("Onboarding Workshop", "Admin Certification", "Team Bootcamp", "Webinar Seat"), 29900),
    "hardware": (("Security Key", "Conference Kit", "Branded Headset", "Dashboard Display"), 7900),
    "services": (("Custom Dashboard Build", "Migration Service", "Priority Support Pack", "Quarterly Review"), 149900),
}
VARIANTS = (("Basic", 1.0), ("Pro", 1.8), ("Max", 3.2))

TICKET_SUBJECTS: dict[str, tuple[str, ...]] = {
    "billing": ("Invoice amount looks wrong", "Need a copy of last invoice", "Refund request", "Update billing contact"),
    "bug": ("Dashboard fails to load", "Export button does nothing", "Wrong totals in report", "Intermittent 500 error"),
    "feature_request": ("Add dark mode", "Support custom fiscal calendar", "Bulk user import", "Scheduled report emails"),
    "how_to": ("How do I add a teammate?", "Setting up SSO", "Create a funnel report", "API rate limits question"),
    "account_access": ("Cannot log in", "Password reset email missing", "2FA device lost", "Unlock my account"),
    "integration": ("Salesforce sync stuck", "Slack alerts not arriving", "Webhook retries failing", "Warehouse export schema"),
}
EVENT_TYPES = ("login", "page_view", "dashboard_viewed", "report_exported", "invite_sent", "integration_connected", "api_call", "feature_used")
EVENT_WEIGHTS = (30, 35, 12, 6, 4, 3, 8, 2)
PAGE_PATHS = ("/home", "/dashboards", "/reports", "/billing", "/settings", "/integrations", "/team")


# ------------------------------------------------------------------ containers
@dataclass(frozen=True)
class TableData:
    name: str
    columns: tuple[str, ...]
    rows: list[Row]


@dataclass(frozen=True)
class Dataset:
    tables: tuple[TableData, ...]

    def table(self, name: str) -> TableData:
        for t in self.tables:
            if t.name == name:
                return t
        raise KeyError(name)

    def counts(self) -> dict[str, int]:
        return {t.name: len(t.rows) for t in self.tables}

    def digest(self) -> str:
        """SHA-256 over every row; equal digests mean identical datasets."""
        h = hashlib.sha256()
        for t in self.tables:
            h.update(t.name.encode())
            for row in t.rows:
                h.update(repr(row).encode())
        return h.hexdigest()


@dataclass(slots=True)
class _Org:
    id: int
    name: str
    industry: str
    country: str
    band: str
    created_at: datetime
    churned_at: datetime | None = None


@dataclass(slots=True)
class _Sub:
    id: int
    org_id: int
    plan_idx: int
    status: str
    cycle: str
    seats: int
    started_at: datetime
    ended_at: datetime | None
    reason: str | None


@dataclass(slots=True)
class _Campaign:
    id: int
    channel: str
    start: date
    end: date | None


@dataclass(slots=True)
class _User:
    id: int
    org_id: int
    created_at: datetime
    activity_end: datetime


@dataclass(frozen=True)
class _Ctx:
    rng: random.Random
    start_ts: datetime
    end_ts: datetime
    end_date: date
    scale: float


# ------------------------------------------------------------------ helpers
def _n(base: int, scale: float, floor: int = 5) -> int:
    return max(floor, int(base * scale))


def _ts(rng: random.Random, lo: datetime, hi: datetime, growth: bool = False) -> datetime:
    """Random instant in [lo, hi]. growth=True skews toward hi (business growing over time)."""
    if hi <= lo:
        return lo
    u = rng.random()
    if growth:
        u = 1.0 - u**1.6
    return lo + timedelta(seconds=int((hi - lo).total_seconds() * u))


def _add_months(dt: datetime, months: int) -> datetime:
    idx = dt.month - 1 + months
    year, month = dt.year + idx // 12, idx % 12 + 1
    return dt.replace(year=year, month=month, day=min(dt.day, calendar.monthrange(year, month)[1]))


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def _pick_campaign(rng: random.Random, campaigns: list[_Campaign], when: date, channel: str | None) -> int | None:
    eligible = [
        c.id for c in campaigns
        if c.start <= when and (c.end is None or when <= c.end) and (channel is None or c.channel == channel)
    ]
    return rng.choice(eligible) if eligible else None


# ------------------------------------------------------------------ table generators
def _gen_plans(ctx: _Ctx) -> list[Row]:
    created = ctx.start_ts - timedelta(days=400)
    return [(pid, name, tier, monthly, annual, limit, True, created) for pid, name, tier, monthly, annual, limit in PLANS]


def _gen_campaigns(ctx: _Ctx) -> tuple[list[Row], list[_Campaign]]:
    rng = ctx.rng
    rows: list[Row] = []
    recs: list[_Campaign] = []
    for cid in range(1, _n(40, ctx.scale, 10) + 1):
        channel = rng.choice(CHANNELS)
        start = ctx.start_ts.date() + timedelta(days=rng.randint(0, 330))
        duration = rng.randint(14, 90)
        budget = rng.randint(20, 800) * 10_000
        planned_end = start + timedelta(days=duration)
        evergreen = rng.random() < 0.15
        if evergreen:
            end, status = None, "active"
            elapsed = min(1.0, (ctx.end_date - start).days / 180)
        elif planned_end > ctx.end_date:
            end, status = planned_end, ("paused" if rng.random() < 0.15 else "active")
            elapsed = max(0.0, (ctx.end_date - start).days / duration)
        else:
            end, status, elapsed = planned_end, "completed", 1.0
        spend = int(budget * elapsed * rng.uniform(0.8, 1.05))
        name = f"{CHANNEL_LABEL[channel]} - {rng.choice(CAMPAIGN_THEMES)} {start:%b %Y} #{cid}"
        rows.append((cid, name, channel, budget, spend, start, end, status))
        recs.append(_Campaign(cid, channel, start, end))
    return rows, recs


def _make_subscriptions(ctx: _Ctx, org: _Org, first_id: int) -> list[_Sub]:
    rng, end_ts = ctx.rng, ctx.end_ts
    out: list[_Sub] = []
    plan_idx = rng.choices(range(4), weights=PLAN_WEIGHTS)[0]
    start = min(org.created_at + timedelta(days=rng.randint(0, 14), hours=rng.randint(0, 23)), end_ts - timedelta(days=1))
    next_id = first_id
    while True:
        cycle = "annual" if plan_idx > 0 and rng.random() < 0.30 else "monthly"
        seats = rng.randint(*SEAT_RANGE[plan_idx])
        upgrade_at = start + timedelta(days=rng.randint(30, 240))
        if plan_idx < 3 and rng.random() < 0.25 and upgrade_at < end_ts - timedelta(days=7):
            out.append(_Sub(next_id, org.id, plan_idx, "canceled", cycle, seats, start, upgrade_at, "upgraded"))
            next_id += 1
            start, plan_idx = upgrade_at, plan_idx + 1
            continue
        churn_at = start + timedelta(days=rng.randint(30, 300))
        if rng.random() < 0.30 and churn_at < end_ts:
            out.append(_Sub(next_id, org.id, plan_idx, "canceled", cycle, seats, start, churn_at, rng.choice(CANCEL_REASONS)))
            org.churned_at = churn_at
        else:
            roll = rng.random()
            if plan_idx > 0 and start > end_ts - timedelta(days=14) and roll < 0.6:
                status = "trialing"
            elif roll > 0.96:
                status = "past_due"
            else:
                status = "active"
            out.append(_Sub(next_id, org.id, plan_idx, status, cycle, seats, start, None, None))
        return out


def _gen_orgs_and_subs(ctx: _Ctx) -> tuple[list[_Org], list[_Sub]]:
    rng = ctx.rng
    orgs: list[_Org] = []
    subs: list[_Sub] = []
    used: set[str] = set()
    for oid in range(1, _n(600, ctx.scale, 20) + 1):
        name = f"{rng.choice(ORG_PREFIX)} {rng.choice(ORG_SUFFIX)}"
        if name in used:
            name = f"{name} {rng.choice(ORG_TAIL)}"
        if name in used:
            name = f"{name} {oid}"
        used.add(name)
        if rng.random() < 0.35:  # pre-existing customer at the start of the window
            created = ctx.start_ts - timedelta(days=rng.randint(1, 240), seconds=rng.randint(0, 86_399))
        else:
            created = _ts(rng, ctx.start_ts, ctx.end_ts - timedelta(days=3), growth=True)
        org = _Org(
            oid, name, rng.choice(INDUSTRIES), rng.choices(COUNTRIES, weights=COUNTRY_WEIGHTS)[0],
            rng.choices(EMPLOYEE_BANDS, weights=EMPLOYEE_WEIGHTS)[0], created,
        )
        new_subs = _make_subscriptions(ctx, org, len(subs) + 1)
        subs.extend(new_subs)
        orgs.append(org)
    return orgs, subs


def _gen_users(ctx: _Ctx, orgs: list[_Org], subs: list[_Sub], campaigns: list[_Campaign]) -> tuple[list[Row], list[_User]]:
    rng = ctx.rng
    seats_by_org: dict[int, int] = {}
    for s in subs:
        seats_by_org[s.org_id] = max(seats_by_org.get(s.org_id, 1), s.seats)
    rows: list[Row] = []
    recs: list[_User] = []
    used_emails: set[str] = set()
    for org in orgs:
        cap = min(ctx.end_ts, org.churned_at) if org.churned_at else ctx.end_ts
        domain = f"{_slug(org.name)}.com"
        n_users = rng.randint(2, 4) + int(min(seats_by_org[org.id], 20) * rng.random())
        for k in range(n_users):
            uid = len(rows) + 1
            first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
            email = f"{first}.{last}@{domain}".lower()
            if email in used_emails:
                email = f"{first}.{last}{uid}@{domain}".lower()
            used_emails.add(email)
            if k == 0:
                created, role = min(org.created_at + timedelta(hours=rng.randint(0, 48)), cap), "admin"
            else:
                created = _ts(rng, org.created_at, min(org.created_at + timedelta(days=90), cap))
                role = rng.choices(USER_ROLES, weights=USER_ROLE_WEIGHTS)[0]
            source = rng.choices(SIGNUP_SOURCES, weights=SIGNUP_WEIGHTS)[0]
            campaign_id: int | None = None
            if source in SOURCE_TO_CHANNEL and rng.random() < 0.75:
                campaign_id = _pick_campaign(rng, campaigns, created.date(), SOURCE_TO_CHANNEL[source])
            churned = org.churned_at is not None
            is_active = (not churned) and rng.random() < 0.90
            activity_end = cap if (is_active or churned) else min(ctx.end_ts, created + timedelta(days=90))
            last_login = None if rng.random() < 0.08 else _ts(rng, created, activity_end)
            rows.append((uid, org.id, email, f"{first} {last}", role, source, campaign_id, created, last_login, is_active))
            recs.append(_User(uid, org.id, created, activity_end))
    return rows, recs


def _gen_products(ctx: _Ctx) -> tuple[list[Row], list[tuple[int, int]]]:
    rng = ctx.rng
    rows: list[Row] = []
    recs: list[tuple[int, int]] = []
    for category, (names, base) in CATALOG.items():
        for name in names:
            for variant, mult in VARIANTS:
                pid = len(rows) + 1
                price = int(base * mult * rng.uniform(0.9, 1.1)) // 100 * 100 + 99
                cost = int(price * rng.uniform(0.2, 0.7))
                created = ctx.start_ts - timedelta(days=rng.randint(30, 400))
                rows.append((pid, f"{category[:3].upper()}-{pid:04d}", f"{name} {variant}", category, price, cost,
                             rng.random() < 0.9, created))
                recs.append((pid, price))
    return rows, recs


def _gen_billing(ctx: _Ctx, orgs: list[_Org], subs: list[_Sub]) -> tuple[list[Row], list[Row]]:
    rng, end_ts = ctx.rng, ctx.end_ts
    org_by_id = {o.id: o for o in orgs}
    invoices: list[Row] = []
    payments: list[Row] = []

    def add_payment(inv_id: int, amount: int, method: str, status: str, when: datetime,
                    refunded: int = 0, refunded_at: datetime | None = None, code: str | None = None) -> None:
        payments.append((len(payments) + 1, inv_id, amount, method, status, refunded, when, refunded_at, code))

    for sub in subs:
        _, _, _, monthly, annual, _ = PLANS[sub.plan_idx]
        if monthly == 0 or sub.status == "trialing":
            continue
        unit = annual if sub.cycle == "annual" else monthly
        org = org_by_id[sub.org_id]
        step = 12 if sub.cycle == "annual" else 1
        horizon = min(sub.ended_at or end_ts, end_ts)
        k = 0
        while True:
            issued = _add_months(sub.started_at, step * k)
            k += 1
            if issued > horizon:
                break
            if issued < ctx.start_ts:
                continue
            amount = unit * sub.seats
            tax = int(round(amount * TAX_RATE[org.country]))
            total = amount + tax
            age_days = (end_ts - issued).days
            roll = rng.random()
            paid_at: datetime | None = None
            if roll < 0.02:
                status = "void"
            elif roll < 0.05 and age_days > 60:
                status = "uncollectible"
            elif age_days <= 25 and roll < 0.55:
                status = "open"
            else:
                status = "paid"
                paid_at = min(issued + timedelta(days=rng.randint(0, 20), hours=rng.randint(0, 23)), end_ts)
            inv_id = len(invoices) + 1
            invoices.append((inv_id, sub.id, sub.org_id, f"INV-{inv_id:07d}", status, amount, tax, "USD",
                             issued, issued + timedelta(days=14), paid_at))

            method = "wire" if sub.plan_idx == 3 and rng.random() < 0.5 else rng.choices(
                ("card", "ach", "wire", "paypal"), weights=(70, 15, 10, 5))[0]
            if status == "uncollectible":
                for attempt in range(2):
                    add_payment(inv_id, total, method, "failed", min(issued + timedelta(days=1 + attempt * 5), end_ts),
                                code=rng.choice(FAILURE_CODES))
            elif status != "void" and rng.random() < 0.08:  # a failed attempt before success / while open
                add_payment(inv_id, total, method, "failed", min(issued + timedelta(days=1), end_ts),
                            code=rng.choice(FAILURE_CODES))
            if status == "paid" and paid_at is not None:
                roll_refund = rng.random()
                if roll_refund < 0.04:
                    when = min(paid_at + timedelta(days=rng.randint(1, 45)), end_ts)
                    if rng.random() < 0.4:
                        add_payment(inv_id, total, method, "refunded", paid_at, total, when)
                    else:
                        add_payment(inv_id, total, method, "partially_refunded", paid_at,
                                    int(total * rng.uniform(0.1, 0.6)), when)
                else:
                    add_payment(inv_id, total, method, "succeeded", paid_at)
    return invoices, payments


def _gen_orders(ctx: _Ctx, orgs: list[_Org], users: list[_User], products: list[tuple[int, int]],
                campaigns: list[_Campaign]) -> tuple[list[Row], list[Row]]:
    rng, end_ts = ctx.rng, ctx.end_ts
    users_by_org: dict[int, list[_User]] = {}
    for u in users:
        users_by_org.setdefault(u.org_id, []).append(u)
    orders: list[Row] = []
    items: list[Row] = []
    for oid in range(1, _n(5200, ctx.scale, 50) + 1):
        org = rng.choice(orgs)
        lo = max(org.created_at + timedelta(days=1), ctx.start_ts)
        hi = min(end_ts, org.churned_at) if org.churned_at else end_ts
        ordered_at = _ts(rng, lo, hi, growth=True)
        user_id = None if rng.random() < 0.03 else rng.choice(users_by_org[org.id]).id

        picked = rng.sample(products, rng.choices((1, 2, 3, 4, 5), weights=(40, 28, 17, 10, 5))[0])
        subtotal = 0
        order_items: list[Row] = []
        for pid, price in picked:
            qty = rng.choice((1, 1, 1, 2, 3, 5, 10))
            unit = int(round(price * rng.choice((1.0, 1.0, 1.0, 0.9, 1.1))))
            disc = int(qty * unit * 0.1) if rng.random() < 0.08 else 0
            subtotal += qty * unit - disc
            order_items.append((0, oid, pid, qty, unit, disc))
        discount = int(subtotal * rng.choice((0.05, 0.10, 0.15, 0.20))) if rng.random() < 0.20 else 0

        roll = rng.random()
        refunded_at: datetime | None = None
        if roll < 0.05:
            status = "refunded"
            refunded_at = min(ordered_at + timedelta(days=rng.randint(1, 30)), end_ts)
        elif roll < 0.11:
            status = "cancelled"
        elif roll < 0.14:
            status = "failed"
        elif (end_ts - ordered_at).days <= 7 and rng.random() < 0.4:
            status = "pending"
        else:
            status = "completed"
        campaign_id = _pick_campaign(rng, campaigns, ordered_at.date(), None) if rng.random() < 0.35 else None

        orders.append((oid, org.id, user_id, campaign_id, status, subtotal, discount, subtotal - discount, "USD",
                       ordered_at, refunded_at))
        for row in order_items:
            items.append((len(items) + 1, *row[1:]))
    return orders, items


def _gen_tickets(ctx: _Ctx, orgs: list[_Org], users: list[_User]) -> list[Row]:
    rng, end_ts = ctx.rng, ctx.end_ts
    users_by_org: dict[int, list[_User]] = {}
    for u in users:
        users_by_org.setdefault(u.org_id, []).append(u)
    rows: list[Row] = []
    for tid in range(1, _n(4200, ctx.scale, 50) + 1):
        org = rng.choice(orgs)
        lo = max(org.created_at + timedelta(days=1), ctx.start_ts)
        hi = min(end_ts, org.churned_at) if org.churned_at else end_ts
        created = _ts(rng, lo, hi, growth=True)
        category = rng.choice(tuple(TICKET_SUBJECTS))
        priority = rng.choices(("low", "medium", "high", "urgent"), weights=(30, 45, 20, 5))[0]
        channel = rng.choice(("email", "chat", "phone", "web"))
        age_hours = (end_ts - created).total_seconds() / 3600
        if age_hours < 72:
            status = rng.choices(("open", "pending", "resolved"), weights=(50, 30, 20))[0]
        else:
            status = rng.choices(("resolved", "closed", "open", "pending"), weights=(55, 38, 4, 3))[0]
        resolved_at = first_response = None
        csat: int | None = None
        if status in ("resolved", "closed"):
            resolved_at = min(created + timedelta(hours=1 + rng.expovariate(1 / 20)), end_ts)
            if rng.random() >= 0.03:
                first_response = min(created + timedelta(minutes=rng.randint(5, 720)), resolved_at)
            if rng.random() < 0.45:
                csat = rng.choices((1, 2, 3, 4, 5), weights=(5, 7, 12, 30, 46))[0]
        elif rng.random() < 0.75:
            first_response = min(created + timedelta(minutes=rng.randint(5, 720)), end_ts)
        user = rng.choice(users_by_org[org.id])
        user_id = None if rng.random() < 0.02 else user.id
        rows.append((tid, org.id, user_id, category, priority, channel, status, rng.choice(TICKET_SUBJECTS[category]),
                     csat, created, first_response, resolved_at))
    return rows


def _gen_events(ctx: _Ctx, users: list[_User]) -> list[Row]:
    rng = ctx.rng
    raw: list[tuple[datetime, int | None, int | None, str, str]] = []
    for u in users:
        if u.created_at >= ctx.start_ts:  # users who pre-date the window have no in-window signup event
            raw.append((u.created_at, u.id, u.org_id, "signup", "{}"))
        lo = max(u.created_at, ctx.start_ts)
        for _ in range(min(150, int(rng.expovariate(1 / 12)))):
            ts = _ts(rng, lo, max(lo, u.activity_end))
            etype = rng.choices(EVENT_TYPES, weights=EVENT_WEIGHTS)[0]
            if etype == "page_view":
                props = {"path": rng.choice(PAGE_PATHS)}
            elif etype == "report_exported":
                props = {"format": rng.choice(("csv", "pdf", "xlsx"))}
            else:
                props = {"device": rng.choice(("desktop", "desktop", "mobile"))}
            raw.append((ts, u.id, u.org_id, etype, json.dumps(props, sort_keys=True)))
    for _ in range(int(len(raw) * 0.03)):  # anonymous traffic: NULL user/org
        raw.append((_ts(rng, ctx.start_ts, ctx.end_ts, growth=True), None, None, "page_view",
                    json.dumps({"path": rng.choice(PAGE_PATHS)}, sort_keys=True)))
    raw.sort(key=lambda r: (r[0], r[1] or 0, r[3]))
    return [(i, uid, oid, etype, props, ts) for i, (ts, uid, oid, etype, props) in enumerate(raw, start=1)]


# ------------------------------------------------------------------ public API
def build_dataset(seed: int = 42, end_date: date = date(2026, 11, 30), scale: float = 1.0) -> Dataset:
    """Build the full 12-table dataset covering the 365 days ending at `end_date`."""
    ctx = _Ctx(
        rng=random.Random(seed),
        start_ts=datetime.combine(end_date - timedelta(days=364), time(0, 0, 0), tzinfo=UTC),
        end_ts=datetime.combine(end_date, time(23, 59, 59), tzinfo=UTC),
        end_date=end_date,
        scale=scale,
    )
    plan_rows = _gen_plans(ctx)
    campaign_rows, campaigns = _gen_campaigns(ctx)
    orgs, subs = _gen_orgs_and_subs(ctx)
    user_rows, users = _gen_users(ctx, orgs, subs, campaigns)
    product_rows, products = _gen_products(ctx)
    invoice_rows, payment_rows = _gen_billing(ctx, orgs, subs)
    order_rows, item_rows = _gen_orders(ctx, orgs, users, products, campaigns)
    ticket_rows = _gen_tickets(ctx, orgs, users)
    event_rows = _gen_events(ctx, users)

    org_rows: list[Row] = [(o.id, o.name, o.industry, o.country, o.band, o.created_at, o.churned_at) for o in orgs]
    sub_rows: list[Row] = [
        (s.id, s.org_id, s.plan_idx + 1, s.status, s.cycle, s.seats, s.started_at, s.ended_at, s.reason) for s in subs
    ]
    by_name: dict[str, list[Row]] = {
        "plans": plan_rows, "organizations": org_rows, "marketing_campaigns": campaign_rows, "users": user_rows,
        "products": product_rows, "subscriptions": sub_rows, "invoices": invoice_rows, "payments": payment_rows,
        "orders": order_rows, "order_items": item_rows, "support_tickets": ticket_rows, "events": event_rows,
    }
    return Dataset(tuple(TableData(name, COLUMNS[name], by_name[name]) for name in INSERT_ORDER))
