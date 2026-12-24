"""Curated question -> SQL exemplars. Each is executed against the real schema at ingest time.

NOTE: the Phase 6 golden evaluation set must use DIFFERENT questions from these, otherwise
the v2 agent is being graded on its own prompt examples.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Difficulty = Literal["easy", "medium", "hard"]


@dataclass(frozen=True)
class FewShotSeed:
    question: str
    sql: str
    difficulty: Difficulty
    tags: tuple[str, ...]


FEW_SHOT_SEEDS: tuple[FewShotSeed, ...] = (
    # ------------------------------------------------------------------ easy
    FewShotSeed("How many organizations are there in each country?",
        """SELECT country, COUNT(*) AS organizations
FROM organizations
GROUP BY country
ORDER BY organizations DESC""", "easy", ("organizations", "group_by")),
    FewShotSeed("List the active plans with their monthly price per seat in dollars.",
        """SELECT name, price_per_seat_monthly_cents / 100.0 AS monthly_price_usd
FROM plans
WHERE is_active
ORDER BY tier""", "easy", ("plans", "money")),
    FewShotSeed("How many support tickets are currently open?",
        """SELECT COUNT(*) AS open_tickets
FROM support_tickets
WHERE status = 'open'""", "easy", ("support_tickets", "filter")),
    FewShotSeed("What is the average order total for completed orders?",
        """SELECT ROUND(AVG(total_cents) / 100.0, 2) AS avg_order_usd
FROM orders
WHERE status = 'completed'""", "easy", ("orders", "aggregate")),
    FewShotSeed("Which marketing channels have the highest total spend?",
        """SELECT channel, SUM(spend_cents) / 100.0 AS total_spend_usd
FROM marketing_campaigns
GROUP BY channel
ORDER BY total_spend_usd DESC""", "easy", ("marketing_campaigns", "group_by")),
    FewShotSeed("How many users have never logged in?",
        """SELECT COUNT(*) AS never_logged_in
FROM users
WHERE last_login_at IS NULL""", "easy", ("users", "null_handling")),
    FewShotSeed("Show the 10 most expensive products.",
        """SELECT name, category, price_cents / 100.0 AS price_usd
FROM products
ORDER BY price_cents DESC
LIMIT 10""", "easy", ("products", "top_n")),
    FewShotSeed("How many invoices are there in each status?",
        """SELECT status, COUNT(*) AS invoices
FROM invoices
GROUP BY status
ORDER BY invoices DESC""", "easy", ("invoices", "group_by")),
    # ---------------------------------------------------------------- medium
    FewShotSeed("What is the monthly revenue from paid invoices, before tax?",
        """SELECT date_trunc('month', issued_at)::date AS month,
       SUM(amount_cents) / 100.0 AS revenue_usd
FROM invoices
WHERE status = 'paid'
GROUP BY 1
ORDER BY 1""", "medium", ("invoices", "date_trunc", "revenue")),
    FewShotSeed("Who are the top 10 organizations by lifetime paid invoice revenue?",
        """SELECT o.name, SUM(i.amount_cents) / 100.0 AS revenue_usd
FROM invoices i
JOIN organizations o ON o.id = i.organization_id
WHERE i.status = 'paid'
GROUP BY o.id, o.name
ORDER BY revenue_usd DESC
LIMIT 10""", "medium", ("invoices", "organizations", "join", "top_n")),
    FewShotSeed("What is the average CSAT score by support ticket category?",
        """SELECT category, ROUND(AVG(csat_score), 2) AS avg_csat, COUNT(csat_score) AS responses
FROM support_tickets
WHERE csat_score IS NOT NULL
GROUP BY category
ORDER BY avg_csat DESC""", "medium", ("support_tickets", "null_handling")),
    FewShotSeed("How many active subscriptions does each plan have?",
        """SELECT p.name AS plan, COUNT(*) AS active_subscriptions
FROM subscriptions s
JOIN plans p ON p.id = s.plan_id
WHERE s.status = 'active'
GROUP BY p.id, p.name, p.tier
ORDER BY p.tier""", "medium", ("subscriptions", "plans", "join")),
    FewShotSeed("How much money was refunded each month?",
        """SELECT date_trunc('month', refunded_at)::date AS month,
       SUM(refunded_amount_cents) / 100.0 AS refunded_usd
FROM payments
WHERE refunded_amount_cents > 0
GROUP BY 1
ORDER BY 1""", "medium", ("payments", "refunds", "date_trunc")),
    FewShotSeed("Which product categories sold the most units in completed orders?",
        """SELECT p.category, SUM(oi.quantity) AS units_sold
FROM order_items oi
JOIN products p ON p.id = oi.product_id
JOIN orders o ON o.id = oi.order_id
WHERE o.status = 'completed'
GROUP BY p.category
ORDER BY units_sold DESC""", "medium", ("order_items", "products", "orders", "join")),
    FewShotSeed("How many users signed up each month through each marketing channel?",
        """SELECT date_trunc('month', u.created_at)::date AS month,
       c.channel,
       COUNT(*) AS signups
FROM users u
JOIN marketing_campaigns c ON c.id = u.acquisition_campaign_id
GROUP BY 1, 2
ORDER BY 1, 2""", "medium", ("users", "marketing_campaigns", "join", "date_trunc")),
    FewShotSeed("What is the average first response time in hours by ticket priority?",
        """SELECT priority,
       ROUND(AVG(EXTRACT(EPOCH FROM (first_response_at - created_at)) / 3600.0)::numeric, 2) AS avg_hours_to_first_response
FROM support_tickets
WHERE first_response_at IS NOT NULL
GROUP BY priority
ORDER BY avg_hours_to_first_response""", "medium", ("support_tickets", "intervals", "null_handling")),
    # ------------------------------------------------------------------ hard
    FewShotSeed("What is the month-over-month growth in paid invoice revenue?",
        """WITH monthly AS (
    SELECT date_trunc('month', issued_at)::date AS month,
           SUM(amount_cents) / 100.0 AS revenue_usd
    FROM invoices
    WHERE status = 'paid'
    GROUP BY 1
)
SELECT month,
       revenue_usd,
       ROUND(100.0 * (revenue_usd - LAG(revenue_usd) OVER (ORDER BY month))
             / NULLIF(LAG(revenue_usd) OVER (ORDER BY month), 0), 1) AS mom_growth_pct
FROM monthly
ORDER BY month""", "hard", ("invoices", "cte", "window", "growth")),
    FewShotSeed("Show login retention by signup-month cohort.",
        """WITH cohorts AS (
    SELECT id AS user_id, date_trunc('month', created_at)::date AS cohort_month
    FROM users
),
cohort_sizes AS (
    SELECT cohort_month, COUNT(*) AS cohort_size
    FROM cohorts
    GROUP BY cohort_month
),
activity AS (
    SELECT DISTINCT user_id, date_trunc('month', occurred_at)::date AS active_month
    FROM events
    WHERE event_type = 'login' AND user_id IS NOT NULL
)
SELECT c.cohort_month,
       (EXTRACT(YEAR FROM age(a.active_month, c.cohort_month)) * 12
        + EXTRACT(MONTH FROM age(a.active_month, c.cohort_month)))::int AS months_since_signup,
       COUNT(DISTINCT a.user_id) AS active_users,
       ROUND(100.0 * COUNT(DISTINCT a.user_id) / s.cohort_size, 1) AS retention_pct
FROM cohorts c
JOIN cohort_sizes s ON s.cohort_month = c.cohort_month
JOIN activity a ON a.user_id = c.user_id AND a.active_month >= c.cohort_month
GROUP BY c.cohort_month, s.cohort_size, months_since_signup
ORDER BY c.cohort_month, months_since_signup""", "hard", ("users", "events", "cte", "cohort", "retention")),
    FewShotSeed("Who are the top 3 organizations by paid revenue within each country?",
        """SELECT country, name, revenue_usd
FROM (
    SELECT o.country, o.name,
           SUM(i.amount_cents) / 100.0 AS revenue_usd,
           RANK() OVER (PARTITION BY o.country ORDER BY SUM(i.amount_cents) DESC) AS rnk
    FROM invoices i
    JOIN organizations o ON o.id = i.organization_id
    WHERE i.status = 'paid'
    GROUP BY o.id, o.country, o.name
) ranked
WHERE rnk <= 3
ORDER BY country, rnk""", "hard", ("window", "rank", "partition")),
    FewShotSeed("What is the cumulative revenue from completed orders by month?",
        """WITH monthly AS (
    SELECT date_trunc('month', ordered_at)::date AS month,
           SUM(total_cents) / 100.0 AS revenue_usd
    FROM orders
    WHERE status = 'completed'
    GROUP BY 1
)
SELECT month,
       revenue_usd,
       SUM(revenue_usd) OVER (ORDER BY month) AS cumulative_revenue_usd
FROM monthly
ORDER BY month""", "hard", ("orders", "cte", "window", "running_total")),
    FewShotSeed("How many customers cancelled each month, excluding upgrades?",
        """SELECT date_trunc('month', ended_at)::date AS month,
       COUNT(*) AS cancellations,
       COUNT(*) FILTER (WHERE cancel_reason = 'too_expensive') AS too_expensive
FROM subscriptions
WHERE status = 'canceled' AND cancel_reason <> 'upgraded'
GROUP BY 1
ORDER BY 1""", "hard", ("subscriptions", "churn", "filter")),
    FewShotSeed("Which organizations' most recent invoice is still unpaid?",
        """WITH latest AS (
    SELECT i.*,
           ROW_NUMBER() OVER (PARTITION BY i.organization_id ORDER BY i.issued_at DESC, i.id DESC) AS rn
    FROM invoices i
)
SELECT o.name, l.invoice_number, l.status, l.amount_cents / 100.0 AS amount_usd, l.due_at
FROM latest l
JOIN organizations o ON o.id = l.organization_id
WHERE l.rn = 1 AND l.status IN ('open', 'uncollectible')
ORDER BY l.due_at""", "hard", ("invoices", "window", "row_number")),
    FewShotSeed("What is the net collected revenue after refunds per month?",
        """SELECT date_trunc('month', processed_at)::date AS month,
       SUM(amount_cents - refunded_amount_cents) / 100.0 AS net_revenue_usd
FROM payments
WHERE status IN ('succeeded', 'refunded', 'partially_refunded')
GROUP BY 1
ORDER BY 1""", "hard", ("payments", "refunds", "revenue")),
    FewShotSeed("What revenue did each marketing campaign generate compared with its spend?",
        """SELECT c.name, c.channel,
       c.spend_cents / 100.0 AS spend_usd,
       COALESCE(SUM(o.total_cents) FILTER (WHERE o.status = 'completed'), 0) / 100.0 AS attributed_revenue_usd,
       ROUND(COALESCE(SUM(o.total_cents) FILTER (WHERE o.status = 'completed'), 0)::numeric
             / NULLIF(c.spend_cents, 0), 2) AS revenue_per_dollar
FROM marketing_campaigns c
LEFT JOIN orders o ON o.campaign_id = c.id
GROUP BY c.id, c.name, c.channel, c.spend_cents
ORDER BY revenue_per_dollar DESC NULLS LAST""", "hard", ("marketing_campaigns", "orders", "roi", "left_join")),
)
