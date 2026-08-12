from __future__ import annotations

import json
import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
PROCESSED = ROOT / "data" / "processed"
FIGURES = ROOT / "figures"
SQL_DIR = ROOT / "sql"
DB_PATH = RAW / "ecommerce.db"
LEGACY_PATH = RAW / "legacy_customers_export.csv"
CATALOG_PATH = RAW / "product_catalog_2024.csv"
for p in [PROCESSED, FIGURES, SQL_DIR]:
    p.mkdir(parents=True, exist_ok=True)

SQL_TEXT = r'''-- Query 1: Calculate recognized revenue, completed-order count, and average order value by product category, net of discounts.
WITH category_order_revenue AS (
    SELECT
        p.category,
        o.order_id,
        SUM(oi.quantity * oi.unit_price * (1 - COALESCE(oi.discount, 0))) AS order_revenue
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    JOIN products AS p ON p.product_id = oi.product_id
    WHERE o.status = 'completed'
    GROUP BY p.category, o.order_id
)
SELECT
    category,
    ROUND(SUM(order_revenue), 2) AS total_revenue,
    COUNT(DISTINCT order_id) AS order_count,
    ROUND(AVG(order_revenue), 2) AS average_order_value
FROM category_order_revenue
GROUP BY category
ORDER BY total_revenue DESC;

-- Query 2: Identify the top 20 customers by lifetime spend, including city and signup date.
SELECT
    c.customer_id,
    c.name AS customer_name,
    c.email,
    c.city,
    c.signup_date,
    COUNT(DISTINCT o.order_id) AS completed_orders,
    ROUND(SUM(oi.quantity * oi.unit_price * (1 - COALESCE(oi.discount, 0))), 2) AS lifetime_spend
FROM customers AS c
JOIN orders AS o ON o.customer_id = c.customer_id
JOIN order_items AS oi ON oi.order_id = o.order_id
WHERE o.status = 'completed'
GROUP BY c.customer_id, c.name, c.email, c.city, c.signup_date
ORDER BY lifetime_spend DESC
LIMIT 20;

-- Query 3: Show the month-over-month revenue trend for the latest 24 months using LAG.
WITH monthly_revenue AS (
    SELECT
        DATE(o.order_date, 'start of month') AS revenue_month,
        SUM(oi.quantity * oi.unit_price * (1 - COALESCE(oi.discount, 0))) AS revenue
    FROM orders AS o
    JOIN order_items AS oi ON oi.order_id = o.order_id
    WHERE o.status = 'completed'
    GROUP BY DATE(o.order_date, 'start of month')
),
latest_month AS (
    SELECT MAX(revenue_month) AS maximum_month FROM monthly_revenue
),
last_24_months AS (
    SELECT mr.*
    FROM monthly_revenue AS mr
    CROSS JOIN latest_month AS lm
    WHERE mr.revenue_month >= DATE(lm.maximum_month, '-23 months')
)
SELECT
    revenue_month,
    ROUND(revenue, 2) AS revenue,
    ROUND(LAG(revenue) OVER (ORDER BY revenue_month), 2) AS previous_month_revenue,
    ROUND(
        (revenue - LAG(revenue) OVER (ORDER BY revenue_month))
        / NULLIF(LAG(revenue) OVER (ORDER BY revenue_month), 0) * 100,
        2
    ) AS month_over_month_change_percent
FROM last_24_months
ORDER BY revenue_month;

-- Query 4: Calculate each category's return rate as the share of line items with negative quantity.
WITH category_returns AS (
    SELECT
        p.category,
        COUNT(*) AS total_order_items,
        SUM(CASE WHEN oi.quantity < 0 THEN 1 ELSE 0 END) AS returned_order_items
    FROM order_items AS oi
    JOIN products AS p ON p.product_id = oi.product_id
    GROUP BY p.category
)
SELECT
    category,
    total_order_items,
    returned_order_items,
    ROUND(returned_order_items * 100.0 / NULLIF(total_order_items, 0), 2) AS return_rate_percent
FROM category_returns
ORDER BY return_rate_percent DESC;

-- Query 5: Find customers who placed completed orders in every one of the latest three calendar quarters.
WITH latest_quarter AS (
    SELECT
        CAST(STRFTIME('%Y', MAX(order_date)) AS INTEGER) AS latest_year,
        CAST((CAST(STRFTIME('%m', MAX(order_date)) AS INTEGER) - 1) / 3 + 1 AS INTEGER) AS latest_q
    FROM orders
),
quarter_orders AS (
    SELECT
        o.customer_id,
        CAST(STRFTIME('%Y', o.order_date) AS INTEGER) * 4
            + CAST((CAST(STRFTIME('%m', o.order_date) AS INTEGER) - 1) / 3 AS INTEGER) AS quarter_index
    FROM orders AS o
    WHERE o.status = 'completed'
),
quarter_bounds AS (
    SELECT latest_year * 4 + (latest_q - 1) AS latest_index FROM latest_quarter
)
SELECT
    c.customer_id,
    c.name AS customer_name,
    c.email,
    COUNT(DISTINCT qo.quarter_index) AS quarters_with_orders
FROM quarter_orders AS qo
JOIN quarter_bounds AS qb
JOIN customers AS c ON c.customer_id = qo.customer_id
WHERE qo.quarter_index BETWEEN qb.latest_index - 2 AND qb.latest_index
GROUP BY c.customer_id, c.name, c.email
HAVING COUNT(DISTINCT qo.quarter_index) = 3
ORDER BY c.customer_id;

-- Query 6: Return the 10 highest-rated products that have at least 15 valid reviews.
SELECT
    p.product_id,
    p.name AS product_name,
    p.category,
    COUNT(r.review_id) AS review_count,
    ROUND(AVG(r.rating), 3) AS average_rating
FROM products AS p
JOIN reviews AS r ON r.product_id = p.product_id
WHERE r.rating BETWEEN 1 AND 5
GROUP BY p.product_id, p.name, p.category
HAVING COUNT(r.review_id) >= 15
ORDER BY average_rating DESC, review_count DESC
LIMIT 10;

-- Query 7: Compare engagement by device among customers who made at least one completed purchase.
SELECT
    ws.device,
    COUNT(*) AS session_count,
    ROUND(AVG(ws.duration_minutes), 2) AS average_session_minutes,
    ROUND(AVG(ws.pages_viewed), 2) AS average_pages_viewed
FROM web_sessions AS ws
WHERE EXISTS (
    SELECT 1
    FROM orders AS o
    WHERE o.customer_id = ws.customer_id
      AND o.status = 'completed'
)
GROUP BY ws.device
ORDER BY average_session_minutes DESC;

-- Query 8: Rank products by recognized revenue within each category.
WITH product_revenue AS (
    SELECT
        p.category,
        p.product_id,
        p.name AS product_name,
        SUM(oi.quantity * oi.unit_price * (1 - COALESCE(oi.discount, 0))) AS revenue
    FROM products AS p
    JOIN order_items AS oi ON oi.product_id = p.product_id
    JOIN orders AS o ON o.order_id = oi.order_id
    WHERE o.status = 'completed'
    GROUP BY p.category, p.product_id, p.name
)
SELECT
    category,
    product_id,
    product_name,
    ROUND(revenue, 2) AS revenue,
    DENSE_RANK() OVER (PARTITION BY category ORDER BY revenue DESC) AS revenue_rank
FROM product_revenue
ORDER BY category, revenue_rank, product_id;

-- Query 9: Calculate payment-method share of completed orders within each customer country.
WITH payment_counts AS (
    SELECT
        c.country,
        o.payment_method,
        COUNT(*) AS order_count
    FROM orders AS o
    JOIN customers AS c ON c.customer_id = o.customer_id
    WHERE o.status = 'completed'
    GROUP BY c.country, o.payment_method
)
SELECT
    country,
    payment_method,
    order_count,
    ROUND(order_count * 100.0 / SUM(order_count) OVER (PARTITION BY country), 2) AS country_order_share_percent
FROM payment_counts
ORDER BY country, country_order_share_percent DESC;

-- Query 10: Measure category profit and effective margin after discounts, product cost, and negative-quantity returns.
SELECT
    p.category,
    ROUND(SUM(oi.quantity * oi.unit_price * (1 - COALESCE(oi.discount, 0))), 2) AS net_revenue,
    ROUND(SUM(oi.quantity * p.cost), 2) AS net_cost,
    ROUND(SUM(oi.quantity * (oi.unit_price * (1 - COALESCE(oi.discount, 0)) - p.cost)), 2) AS net_profit,
    ROUND(
        SUM(oi.quantity * (oi.unit_price * (1 - COALESCE(oi.discount, 0)) - p.cost))
        / NULLIF(SUM(oi.quantity * oi.unit_price * (1 - COALESCE(oi.discount, 0))), 0) * 100,
        2
    ) AS effective_margin_percent
FROM orders AS o
JOIN order_items AS oi ON oi.order_id = o.order_id
JOIN products AS p ON p.product_id = oi.product_id
WHERE o.status = 'completed'
GROUP BY p.category
ORDER BY net_profit DESC;
'''
(SQL_DIR/'queries.sql').write_text(SQL_TEXT, encoding='utf-8')

QUERY_TEXTS = []
for block in re.split(r'(?=-- Query \d+:)', SQL_TEXT):
    block = block.strip()
    if block:
        comment, _, sql = block.partition('\n')
        QUERY_TEXTS.append((comment[3:].strip(), sql.strip()))


def normalize_text(series: pd.Series) -> pd.Series:
    return (series.astype('string').str.strip().str.lower().str.replace(r'\s+', ' ', regex=True))


def parse_legacy_date(value):
    if pd.isna(value):
        return pd.NaT
    s = str(value).strip()
    formats = ['%d-%b-%Y', '%B %d, %Y', '%m/%d/%Y', '%Y-%m-%d']
    for fmt in formats:
        try:
            return pd.Timestamp(datetime.strptime(s, fmt))
        except ValueError:
            pass
    return pd.NaT


def first_non_missing(series):
    for v in series:
        if pd.notna(v) and str(v).strip() != '':
            return v
    return pd.NA


def percentile_scores(values: np.ndarray, reverse: bool = False) -> np.ndarray:
    values = np.asarray(values, dtype=float)
    cuts = np.percentile(values, [20, 40, 60, 80])
    # searchsorted is the NumPy equivalent of manually placing each value into quintile boundaries.
    scores = np.searchsorted(cuts, values, side='right') + 1
    if reverse:
        scores = 6 - scores
    return scores.astype(int)


def dataframe_to_records(df: pd.DataFrame, n=8):
    d = df.head(n).copy()
    for col in d.select_dtypes(include=['datetime64[ns]']).columns:
        d[col] = d[col].dt.strftime('%Y-%m-%d')
    return d.fillna('').to_dict('records')


@dataclass
class Results:
    metrics: dict
    sql_outputs: dict
    dataframes: dict


def run_analysis() -> Results:
    con = sqlite3.connect(DB_PATH)
    tables = {t: pd.read_sql_query(f'SELECT * FROM {t}', con) for t in ['customers','products','orders','order_items','reviews','web_sessions']}
    customers = tables['customers'].copy()
    products = tables['products'].copy()
    orders = tables['orders'].copy()
    order_items = tables['order_items'].copy()
    reviews = tables['reviews'].copy()
    sessions = tables['web_sessions'].copy()

    # SQL outputs (raw database, as required in Phase 1)
    sql_outputs = {}
    for i, (desc, sql) in enumerate(QUERY_TEXTS, start=1):
        out = pd.read_sql_query(sql, con)
        sql_outputs[f'query_{i:02d}'] = out
        out.to_csv(PROCESSED/f'sql_query_{i:02d}.csv', index=False)
    con.close()

    # Dates
    customers['signup_date'] = pd.to_datetime(customers['signup_date'], errors='coerce')
    orders['order_date'] = pd.to_datetime(orders['order_date'], errors='coerce')
    reviews['review_date'] = pd.to_datetime(reviews['review_date'], errors='coerce')
    sessions['session_date'] = pd.to_datetime(sessions['session_date'], errors='coerce')

    # Customer cleaning and explicit missing-value flags
    customers['city_missing'] = customers['city'].isna()
    customers['age_missing'] = customers['age'].isna()
    customers['gender_missing'] = customers['gender'].isna()
    country_city_mode = customers.dropna(subset=['city']).groupby('country')['city'].agg(lambda x: x.mode().iloc[0])
    customers['city_clean'] = customers['city']
    customers.loc[customers['city_clean'].isna(), 'city_clean'] = customers.loc[customers['city_clean'].isna(), 'country'].map(country_city_mode)
    customers['city_clean'] = customers['city_clean'].fillna('Unknown')
    group_age = customers.groupby(['country','gender'], dropna=False)['age'].median()
    country_age = customers.groupby('country')['age'].median()
    global_age = float(customers['age'].median())
    def impute_age(row):
        if pd.notna(row['age']): return int(row['age'])
        key = (row['country'], row['gender'])
        v = group_age.get(key, np.nan)
        if pd.isna(v): v = country_age.get(row['country'], np.nan)
        if pd.isna(v): v = global_age
        return int(round(float(v)))
    customers['age_clean'] = customers.apply(impute_age, axis=1)
    customers['gender_clean'] = customers['gender'].fillna('Unknown')
    customers['name_clean'] = customers['name'].astype('string').str.strip().str.title()
    customers['email_normalized'] = normalize_text(customers['email'])
    customers['name_normalized'] = normalize_text(customers['name'])
    customers['city_normalized'] = normalize_text(customers['city_clean'])
    customers['customer_key'] = customers['customer_id'].map(lambda x: f'DB{x:05d}')
    customers['source'] = 'database'

    # Legacy cleaning and deduplication
    legacy = pd.read_csv(LEGACY_PATH)
    legacy.columns = [c.strip().lower().replace(' ','_') for c in legacy.columns]
    legacy = legacy.rename(columns={'customer_name':'name','email_addr':'email','signup_dt':'signup_date','home_city':'city','marketing_segment':'marketing_segment'})
    legacy_before = len(legacy)
    blank_mask = legacy[['name','email','signup_date','city','marketing_segment']].isna().all(axis=1)
    junk_mask = legacy['name'].astype('string').str.contains(r'^\s*test\s+account\s*$', case=False, na=False) | legacy['email'].astype('string').str.contains(r'^\s*test@test\.com\s*$', case=False, na=False)
    legacy = legacy.loc[~blank_mask & ~junk_mask].copy()
    legacy['signup_date_raw'] = legacy['signup_date']
    legacy['signup_date'] = legacy['signup_date'].map(parse_legacy_date)
    legacy['name_clean'] = legacy['name'].astype('string').str.strip().str.title()
    legacy['email_normalized'] = normalize_text(legacy['email'])
    legacy['name_normalized'] = normalize_text(legacy['name'])
    legacy['city_clean'] = legacy['city'].astype('string').str.strip().str.title()
    legacy['city_normalized'] = normalize_text(legacy['city'])
    legacy['record_completeness'] = legacy[['name','email','signup_date','city','marketing_segment']].notna().sum(axis=1)
    legacy = legacy.sort_values(['record_completeness','signup_date'], ascending=[False, True])
    # email is the primary business key; records without email use normalized name + city.
    with_email = legacy[legacy['email_normalized'].notna()].drop_duplicates('email_normalized', keep='first')
    no_email = legacy[legacy['email_normalized'].isna()].drop_duplicates(['name_normalized','city_normalized'], keep='first')
    legacy_dedup = pd.concat([with_email, no_email], ignore_index=True)
    # Additional fuzzy merge candidates: same city, very similar names, at least one missing email.
    drop_indices = set()
    for city, grp in legacy_dedup.groupby('city_normalized', dropna=False):
        inds = list(grp.index)
        for a in range(len(inds)):
            if inds[a] in drop_indices: continue
            for b in range(a+1, len(inds)):
                ia, ib = inds[a], inds[b]
                na, nb = str(legacy_dedup.at[ia,'name_normalized']), str(legacy_dedup.at[ib,'name_normalized'])
                sim = SequenceMatcher(None, na, nb).ratio()
                ea, eb = legacy_dedup.at[ia,'email_normalized'], legacy_dedup.at[ib,'email_normalized']
                if sim >= 0.94 and (pd.isna(ea) or pd.isna(eb) or ea == eb):
                    # Keep the more complete row.
                    keep, drop = (ia, ib) if legacy_dedup.at[ia,'record_completeness'] >= legacy_dedup.at[ib,'record_completeness'] else (ib, ia)
                    drop_indices.add(drop)
    legacy_dedup = legacy_dedup.drop(index=list(drop_indices)).reset_index(drop=True)
    legacy_dedup['legacy_key'] = [f'LEG{i+1:05d}' for i in range(len(legacy_dedup))]

    # Integrate legacy attributes into database customers, then append unmatched legacy rows.
    email_to_db = customers.set_index('email_normalized')['customer_id'].to_dict()
    name_city_to_db = customers.set_index(['name_normalized','city_normalized'])['customer_id'].to_dict()
    def match_legacy(row):
        e = row['email_normalized']
        if pd.notna(e) and e in email_to_db: return email_to_db[e]
        key = (row['name_normalized'], row['city_normalized'])
        return name_city_to_db.get(key, pd.NA)
    legacy_dedup['matched_customer_id'] = legacy_dedup.apply(match_legacy, axis=1)
    legacy_match = legacy_dedup.dropna(subset=['matched_customer_id']).copy()
    legacy_match['matched_customer_id'] = legacy_match['matched_customer_id'].astype(int)
    attr = legacy_match.sort_values('record_completeness', ascending=False).drop_duplicates('matched_customer_id').set_index('matched_customer_id')
    customers['legacy_marketing_segment'] = customers['customer_id'].map(attr['marketing_segment'])
    customers['legacy_signup_date'] = customers['customer_id'].map(attr['signup_date'])
    unmatched = legacy_dedup[legacy_dedup['matched_customer_id'].isna()].copy()
    legacy_only = pd.DataFrame({
        'customer_id': pd.NA,
        'name': unmatched['name_clean'],
        'email': unmatched['email'],
        'signup_date': unmatched['signup_date'],
        'city': unmatched['city_clean'],
        'country': 'Unknown',
        'age': pd.NA,
        'gender': pd.NA,
        'city_missing': unmatched['city_clean'].isna(),
        'age_missing': True,
        'gender_missing': True,
        'city_clean': unmatched['city_clean'].fillna('Unknown'),
        'age_clean': int(round(global_age)),
        'gender_clean': 'Unknown',
        'name_clean': unmatched['name_clean'],
        'email_normalized': unmatched['email_normalized'],
        'name_normalized': unmatched['name_normalized'],
        'city_normalized': unmatched['city_normalized'],
        'customer_key': unmatched['legacy_key'],
        'source': 'legacy_only',
        'legacy_marketing_segment': unmatched['marketing_segment'],
        'legacy_signup_date': unmatched['signup_date'],
    })
    integrated_customers = pd.concat([customers, legacy_only], ignore_index=True, sort=False)

    # Product cleaning and catalog reconciliation
    q1, q3 = products['unit_price'].quantile([0.25,0.75]); iqr = q3-q1
    lower, upper = q1-1.5*iqr, q3+1.5*iqr
    products['unit_price_raw'] = products['unit_price']
    products['price_outlier'] = (products['unit_price'] < lower) | (products['unit_price'] > upper)
    valid_subcat_median = products.loc[~products['price_outlier']].groupby('subcategory')['unit_price'].median()
    fallback_price = products.loc[~products['price_outlier'],'unit_price'].median()
    products['unit_price_clean'] = products.apply(lambda r: valid_subcat_median.get(r['subcategory'], fallback_price) if r['price_outlier'] else r['unit_price'], axis=1)
    catalog = pd.read_csv(CATALOG_PATH).rename(columns={'SKU':'product_id','item_name':'catalog_name','dept':'catalog_category','list_price_usd':'catalog_price','supplier_cost':'catalog_cost'})
    catalog['catalog_price_raw'] = catalog['catalog_price']
    merged_products = products.merge(catalog, on='product_id', how='outer', indicator=True)
    merged_products['source_status'] = merged_products['_merge'].map({'both':'both','left_only':'database_only','right_only':'catalog_only'}).astype('string')
    merged_products['product_name'] = merged_products['name'].combine_first(merged_products['catalog_name'])
    merged_products['category_clean'] = merged_products['category'].combine_first(merged_products['catalog_category'])
    merged_products['cost_clean'] = merged_products['cost'].combine_first(merged_products['catalog_cost'])
    merged_products['price_difference'] = merged_products['unit_price_raw'] - merged_products['catalog_price_raw']
    merged_products.drop(columns=['_merge'], inplace=True)

    # Order-item duplicate handling and adjusted price policy
    duplicate_subset = ['order_id','product_id','quantity','unit_price','discount']
    dup_count = int(order_items.duplicated(subset=duplicate_subset).sum())
    order_items_clean = order_items.drop_duplicates(subset=duplicate_subset, keep='first').copy()
    price_map = products.set_index('product_id')[['unit_price_clean','price_outlier','cost','category','subcategory','name']]
    order_items_clean = order_items_clean.merge(price_map, left_on='product_id', right_index=True, how='left')
    order_items_clean['unit_price_raw'] = order_items_clean['unit_price']
    order_items_clean['unit_price_adjusted'] = np.where(order_items_clean['price_outlier'], order_items_clean['unit_price_clean'], order_items_clean['unit_price'])
    order_items_clean['is_return'] = order_items_clean['quantity'] < 0
    order_items_clean['gross_revenue'] = order_items_clean['quantity'] * order_items_clean['unit_price_adjusted']
    order_items_clean['discount_amount'] = order_items_clean['gross_revenue'] * order_items_clean['discount']
    order_items_clean['net_revenue'] = order_items_clean['quantity'] * order_items_clean['unit_price_adjusted'] * (1-order_items_clean['discount'])
    order_items_clean['net_cost'] = order_items_clean['quantity'] * order_items_clean['cost']
    order_items_clean['net_profit'] = order_items_clean['net_revenue'] - order_items_clean['net_cost']

    # Review policy: keep rows, flag invalid ratings and missing text; invalid ratings are excluded from rating analysis.
    reviews['rating_valid'] = reviews['rating'].between(1,5)
    reviews['rating_clean'] = reviews['rating'].where(reviews['rating_valid'])
    reviews['review_text_missing'] = reviews['review_text'].isna()
    reviews['review_text_clean'] = reviews['review_text'].fillna('')

    # Save core cleaned data
    integrated_customers.to_csv(PROCESSED/'clean_customers.csv', index=False)
    merged_products.to_csv(PROCESSED/'clean_products.csv', index=False)
    orders.to_csv(PROCESSED/'clean_orders.csv', index=False)
    order_items_clean.to_csv(PROCESSED/'clean_order_items.csv', index=False)
    reviews.to_csv(PROCESSED/'clean_reviews.csv', index=False)
    sessions.to_csv(PROCESSED/'clean_web_sessions.csv', index=False)
    legacy_dedup.to_csv(PROCESSED/'legacy_customers_clean.csv', index=False)
    merged_products[['product_id','product_name','source_status','category_clean','unit_price_raw','catalog_price_raw','price_outlier','in_stock_units']].to_csv(PROCESSED/'product_source_reconciliation.csv', index=False)

    # Analysis base: completed orders only. Negative quantities remain as returns/adjustments.
    lines = order_items_clean.merge(orders[['order_id','customer_id','order_date','status','payment_method']], on='order_id', how='left')
    completed = lines[lines['status'].eq('completed')].copy()
    positive_completed = completed[completed['quantity'] > 0].copy()

    # RFM: pandas creates customer aggregates; all scoring is computed on raw NumPy arrays.
    reference_date = orders['order_date'].max().normalize() + pd.Timedelta(days=1)
    rfm_base = completed.groupby('customer_id').agg(
        last_order_date=('order_date','max'),
        frequency=('order_id','nunique'),
        monetary=('net_revenue','sum')
    ).reset_index()
    rfm_base['recency'] = (reference_date - rfm_base['last_order_date'].dt.normalize()).dt.days
    rec = rfm_base['recency'].to_numpy(float)
    freq = rfm_base['frequency'].to_numpy(float)
    mon = rfm_base['monetary'].to_numpy(float)
    rfm_base['r_score'] = percentile_scores(rec, reverse=True)
    rfm_base['f_score'] = percentile_scores(freq)
    rfm_base['m_score'] = percentile_scores(mon)
    rfm_base['rfm_weighted_score'] = 0.30*rfm_base['r_score'] + 0.30*rfm_base['f_score'] + 0.40*rfm_base['m_score']
    score = rfm_base['rfm_weighted_score'].to_numpy()
    rfm_base['segment'] = np.select(
        [score>=4.5, score>=3.5, score>=2.5, score>=1.5],
        ['Champions','Loyal','Potential','At Risk'],
        default='Hibernating'
    )
    rfm = rfm_base.merge(customers[['customer_id','name_clean','city_clean','country','age_clean','gender_clean']], on='customer_id', how='left')
    rfm.to_csv(PROCESSED/'rfm_segments.csv', index=False)

    # NumPy cosine product similarity and recommendations.
    purchase_qty = positive_completed.groupby(['customer_id','product_id'])['quantity'].sum().reset_index()
    customer_ids = np.array(sorted(purchase_qty['customer_id'].unique()))
    product_ids = np.array(sorted(products['product_id'].unique()))
    c_index = {c:i for i,c in enumerate(customer_ids)}
    p_index = {p:i for i,p in enumerate(product_ids)}
    matrix = np.zeros((len(customer_ids), len(product_ids)), dtype=float)
    for row in purchase_qty.itertuples(index=False):
        matrix[c_index[row.customer_id], p_index[row.product_id]] = row.quantity
    product_dot = matrix.T @ matrix
    product_norms = np.linalg.norm(matrix, axis=0)
    denom = np.outer(product_norms, product_norms)
    similarity = np.divide(product_dot, denom, out=np.zeros_like(product_dot), where=denom!=0)
    np.fill_diagonal(similarity, 1.0)
    # Choose one strong-history customer from as many segments as possible.
    history_counts = (matrix>0).sum(axis=1)
    candidate = rfm.set_index('customer_id').reindex(customer_ids).copy()
    candidate['history_count'] = history_counts
    samples=[]
    for seg in ['Champions','Loyal','Potential','At Risk','Hibernating']:
        sub=candidate[(candidate['segment']==seg)&(candidate['history_count']>=3)].sort_values(['history_count','monetary'], ascending=False)
        if len(sub): samples.append(int(sub.index[0]))
    if len(samples)<5:
        for cid in customer_ids[np.argsort(-history_counts)]:
            if int(cid) not in samples:
                samples.append(int(cid))
            if len(samples)==5: break
    rec_rows=[]
    product_name_map=products.set_index('product_id')['name'].to_dict()
    for cid in samples[:5]:
        u=matrix[c_index[cid]]
        scores=u @ similarity
        scores[u>0] = -np.inf
        top=np.argsort(-scores)[:3]
        for rank, idx in enumerate(top,1):
            rec_rows.append({'customer_id':cid,'customer_name':customers.set_index('customer_id').at[cid,'name_clean'],'segment':rfm.set_index('customer_id').at[cid,'segment'],'recommendation_rank':rank,'product_id':int(product_ids[idx]),'product_name':product_name_map[int(product_ids[idx])],'similarity_score':float(scores[idx])})
    recommendations=pd.DataFrame(rec_rows)
    recommendations.to_csv(PROCESSED/'customer_recommendations.csv', index=False)

    # Normal-equation regression on cleaned monthly revenue.
    monthly = completed.assign(month=completed['order_date'].dt.to_period('M').dt.to_timestamp()).groupby('month')['net_revenue'].sum().sort_index()
    all_months = pd.date_range(monthly.index.min(), monthly.index.max(), freq='MS')
    monthly = monthly.reindex(all_months, fill_value=0.0)
    y=monthly.to_numpy(float); x=np.arange(len(y),dtype=float)
    X=np.column_stack([np.ones(len(x)),x])
    beta=np.linalg.pinv(X.T@X)@(X.T@y)
    yhat=X@beta
    residuals=y-yhat
    sse=float(residuals@residuals); sst=float(((y-y.mean())@(y-y.mean())))
    r2=1-sse/sst if sst else np.nan
    sigma2=sse/max(len(y)-2,1)
    xtx_inv=np.linalg.pinv(X.T@X)
    future_x=np.array([len(y),len(y)+1],dtype=float)
    X0=np.column_stack([np.ones(2),future_x])
    forecasts=X0@beta
    se_pred=np.sqrt([sigma2*(1+row@xtx_inv@row.T) for row in X0])
    lower_pi=forecasts-1.96*se_pred; upper_pi=forecasts+1.96*se_pred
    future_months=pd.date_range(all_months[-1]+pd.offsets.MonthBegin(1), periods=2, freq='MS')
    monthly_df=pd.DataFrame({'month':all_months,'revenue':y,'trend_fitted':yhat})
    forecast_df=pd.DataFrame({'month':future_months,'forecast_revenue':forecasts,'lower_95':lower_pi,'upper_95':upper_pi})
    monthly_df.to_csv(PROCESSED/'monthly_revenue_clean.csv', index=False)
    forecast_df.to_csv(PROCESSED/'regression_forecast.csv', index=False)
    pd.DataFrame([{'intercept':beta[0],'slope_per_month':beta[1],'r_squared':r2,'residual_std_error':math.sqrt(sigma2)}]).to_csv(PROCESSED/'regression_model.csv', index=False)

    # Monte Carlo stockout simulation (10,000 trials, 30-day horizon, recent 180-day rate).
    horizon=30; trials=10000
    max_date=orders['order_date'].max(); recent_start=max_date-pd.Timedelta(days=179)
    recent=positive_completed[positive_completed['order_date']>=recent_start]
    recent_units=recent.groupby('product_id')['quantity'].sum()
    rng=np.random.default_rng(20260721)
    stock_rows=[]
    inventory=merged_products[merged_products['in_stock_units'].notna() & merged_products['product_id'].notna()].copy()
    for row in inventory.itertuples(index=False):
        pid=int(row.product_id); stock=int(row.in_stock_units); daily_rate=float(recent_units.get(pid,0))/180.0
        simulated=rng.poisson(lam=daily_rate, size=(trials,horizon)).sum(axis=1)
        p=float(np.mean(simulated>stock))
        se=math.sqrt(p*(1-p)/trials) if trials else np.nan
        mean=float(simulated.mean()); std=float(simulated.std(ddof=1))
        reorder=int(math.ceil(mean+1.645*std))
        dlow,dhigh=np.quantile(simulated,[.025,.975])
        stock_rows.append({'product_id':pid,'product_name':row.product_name,'category':row.category_clean,'current_stock':stock,'recent_daily_demand_rate':daily_rate,'mean_30_day_demand':mean,'demand_95_low':float(dlow),'demand_95_high':float(dhigh),'stockout_probability':p,'probability_ci_low':max(0,p-1.96*se),'probability_ci_high':min(1,p+1.96*se),'recommended_reorder_point':reorder,'recommended_order_quantity':max(0,reorder-stock)})
    stockout=pd.DataFrame(stock_rows).sort_values(['stockout_probability','mean_30_day_demand'], ascending=False)
    stockout.to_csv(PROCESSED/'stockout_results.csv', index=False)

    # Phase 4 business insight tables.
    segment_summary=rfm.groupby('segment').agg(customers=('customer_id','size'),revenue=('monetary','sum'),avg_revenue=('monetary','mean'),avg_age=('age_clean','mean'),median_recency=('recency','median'),avg_frequency=('frequency','mean')).reset_index().sort_values('revenue',ascending=False)
    segment_summary.to_csv(PROCESSED/'insight_01_rfm_segment_summary.csv',index=False)

    monthly_insight=monthly_df.copy(); monthly_insight['rolling_3_month']=monthly_insight['revenue'].rolling(3,min_periods=1).mean(); monthly_insight['month_number']=monthly_insight['month'].dt.month
    seasonality=monthly_insight.groupby('month_number')['revenue'].mean().reset_index()
    seasonality.to_csv(PROCESSED/'insight_02_seasonality.csv',index=False)

    category_profit=completed.groupby('category').agg(net_revenue=('net_revenue','sum'),net_cost=('net_cost','sum'),net_profit=('net_profit','sum'),return_lines=('is_return','sum')).reset_index()
    category_profit['effective_margin_percent']=np.where(category_profit['net_revenue']!=0,category_profit['net_profit']/category_profit['net_revenue']*100,np.nan)
    category_profit=category_profit.sort_values('effective_margin_percent',ascending=False)
    category_profit.to_csv(PROCESSED/'insight_03_category_margin.csv',index=False)

    valid_review=reviews[reviews['rating_valid']].groupby('product_id').agg(average_rating=('rating_clean','mean'),review_count=('review_id','size')).reset_index()
    cust_prod=positive_completed.groupby(['product_id','customer_id'])['order_id'].nunique().reset_index(name='distinct_orders')
    repeat=cust_prod.groupby('product_id').agg(purchasing_customers=('customer_id','size'),repeat_customers=('distinct_orders',lambda s:int((s>=2).sum()))).reset_index()
    repeat['repeat_purchase_rate']=repeat['repeat_customers']/repeat['purchasing_customers']
    rating_repeat=valid_review.merge(repeat,on='product_id',how='inner').merge(products[['product_id','name','category']],on='product_id',how='left')
    rating_repeat=rating_repeat[rating_repeat['review_count']>=5].copy()
    rating_repeat.to_csv(PROCESSED/'insight_04_rating_repeat.csv',index=False)
    rating_repeat_corr=float(np.corrcoef(rating_repeat['average_rating'].to_numpy(),rating_repeat['repeat_purchase_rate'].to_numpy())[0,1])

    # Session conversion: next completed order within seven days.
    completed_orders=orders[orders['status'].eq('completed')][['customer_id','order_date']].sort_values(['customer_id','order_date'])
    s=sessions.sort_values(['customer_id','session_date']).copy()
    # merge_asof requires global sorting by merge key first, then by key.
    s2=s.sort_values(['session_date','customer_id'])
    o2=completed_orders.rename(columns={'order_date':'next_order_date'}).sort_values(['next_order_date','customer_id'])
    converted=pd.merge_asof(s2,o2,left_on='session_date',right_on='next_order_date',by='customer_id',direction='forward',allow_exact_matches=True)
    converted['days_to_order']=(converted['next_order_date']-converted['session_date']).dt.total_seconds()/86400
    converted['converted_7d']=converted['days_to_order'].between(0,7,inclusive='both')
    converted=converted.merge(customers[['customer_id','country']],on='customer_id',how='left')
    device_country=converted.groupby(['device','country']).agg(sessions=('session_id','size'),conversion_rate=('converted_7d','mean'),avg_duration=('duration_minutes','mean'),avg_pages=('pages_viewed','mean')).reset_index()
    device_country=device_country[device_country['sessions']>=30].copy()
    device_country['conversion_percent']=device_country['conversion_rate']*100
    device_country=device_country.sort_values(['conversion_rate','avg_duration'],ascending=False)
    device_country.to_csv(PROCESSED/'insight_05_device_country_conversion.csv',index=False)

    forecast_df.to_csv(PROCESSED/'insight_06_revenue_forecast.csv',index=False)
    top5_stockout=stockout.head(5).copy(); top5_stockout.to_csv(PROCESSED/'insight_07_stockout_top5.csv',index=False)

    raw_completed=order_items.drop_duplicates(subset=duplicate_subset).merge(orders[['order_id','status']],on='order_id').merge(products[['product_id','category']],on='product_id')
    raw_completed=raw_completed[raw_completed['status'].eq('completed')]
    raw_cat=raw_completed.assign(raw_revenue=lambda d:d['quantity']*d['unit_price']*(1-d['discount'])).groupby('category')['raw_revenue'].sum()
    clean_cat=completed.groupby('category')['net_revenue'].sum()
    dq_impact=pd.concat([raw_cat.rename('raw_revenue'),clean_cat.rename('cleaned_revenue')],axis=1).reset_index()
    dq_impact['difference']=dq_impact['cleaned_revenue']-dq_impact['raw_revenue']
    dq_impact['change_percent']=dq_impact['difference']/dq_impact['raw_revenue']*100
    dq_impact.to_csv(PROCESSED/'insight_08_data_quality_impact.csv',index=False)

    # Data-quality summary
    data_quality = pd.DataFrame([
        {'issue':'Missing customer city','before_count':int(tables['customers']['city'].isna().sum()),'after_count':int(integrated_customers['city_clean'].isna().sum()),'policy':'Impute country mode; retain city_missing flag'},
        {'issue':'Missing customer age','before_count':int(tables['customers']['age'].isna().sum()),'after_count':int(integrated_customers['age_clean'].isna().sum()),'policy':'Median within country/gender, then country/global fallback; retain age_missing flag'},
        {'issue':'Missing customer gender','before_count':int(tables['customers']['gender'].isna().sum()),'after_count':int(integrated_customers['gender_clean'].isna().sum()),'policy':'Use Unknown; retain gender_missing flag'},
        {'issue':'Missing review text','before_count':int(tables['reviews']['review_text'].isna().sum()),'after_count':int(reviews['review_text_clean'].isna().sum()),'policy':'Keep rating; blank text plus review_text_missing flag'},
        {'issue':'Invalid review ratings','before_count':int((~reviews['rating_valid']).sum()),'after_count':int(reviews['rating_clean'].isna().sum()),'policy':'Flag and exclude from rating statistics; do not fabricate rating'},
        {'issue':'Duplicate order item business rows','before_count':dup_count,'after_count':0,'policy':'Keep first row by business fields; preserve negative quantities as returns'},
        {'issue':'Product price outliers','before_count':int(products['price_outlier'].sum()),'after_count':0,'policy':'IQR flag; replace analytical price with non-outlier subcategory median; retain raw price and flag'},
        {'issue':'Legacy raw rows removed/merged','before_count':legacy_before,'after_count':len(legacy_dedup),'policy':'Remove blank/test rows; deduplicate by normalized email, then name+city, then high-similarity check'},
    ])
    data_quality.to_csv(PROCESSED/'data_quality_summary.csv',index=False)

    # Other useful reshapes/time series required by Phase 2.
    category_month=completed.assign(month=completed['order_date'].dt.to_period('M').astype(str)).pivot_table(index='category',columns='month',values='net_revenue',aggfunc='sum',fill_value=0)
    category_month.to_csv(PROCESSED/'category_month_revenue_pivot.csv')
    weekly_active=orders[orders['status'].eq('completed')].set_index('order_date').resample('W')['customer_id'].nunique().rename('weekly_active_customers').reset_index()
    weekly_active.to_csv(PROCESSED/'weekly_active_customers.csv',index=False)

    metrics = {
        'database_rows': {k:int(len(v)) for k,v in tables.items()},
        'legacy_rows_raw': int(legacy_before),
        'legacy_rows_clean': int(len(legacy_dedup)),
        'legacy_matched_db': int(legacy_dedup['matched_customer_id'].notna().sum()),
        'legacy_unmatched': int(legacy_dedup['matched_customer_id'].isna().sum()),
        'duplicate_order_items_removed': dup_count,
        'price_outlier_count': int(products['price_outlier'].sum()),
        'price_outlier_ids': products.loc[products['price_outlier'],'product_id'].astype(int).tolist(),
        'invalid_ratings': int((~reviews['rating_valid']).sum()),
        'missing_review_text': int(reviews['review_text_missing'].sum()),
        'top_rfm_segment': str(segment_summary.iloc[0]['segment']),
        'top_rfm_segment_revenue': float(segment_summary.iloc[0]['revenue']),
        'top_margin_category': str(category_profit.iloc[0]['category']),
        'top_margin_percent': float(category_profit.iloc[0]['effective_margin_percent']),
        'rating_repeat_correlation': rating_repeat_corr,
        'top_device_country': f"{device_country.iloc[0]['device']} / {device_country.iloc[0]['country']}",
        'top_device_country_conversion': float(device_country.iloc[0]['conversion_percent']),
        'regression_intercept': float(beta[0]),
        'regression_slope': float(beta[1]),
        'regression_r2': float(r2),
        'forecast_month_1': future_months[0].strftime('%Y-%m'),
        'forecast_value_1': float(forecasts[0]),
        'forecast_month_2': future_months[1].strftime('%Y-%m'),
        'forecast_value_2': float(forecasts[1]),
        'peak_season_month': int(seasonality.loc[seasonality['revenue'].idxmax(),'month_number']),
        'trough_season_month': int(seasonality.loc[seasonality['revenue'].idxmin(),'month_number']),
        'raw_top_revenue_category': str(dq_impact.sort_values('raw_revenue',ascending=False).iloc[0]['category']),
        'clean_top_revenue_category': str(dq_impact.sort_values('cleaned_revenue',ascending=False).iloc[0]['category']),
        'raw_total_completed_revenue': float(dq_impact['raw_revenue'].sum()),
        'clean_total_completed_revenue': float(dq_impact['cleaned_revenue'].sum()),
        'top_stockout_product': str(top5_stockout.iloc[0]['product_name']),
        'top_stockout_probability': float(top5_stockout.iloc[0]['stockout_probability']),
        'latest_order_date': orders['order_date'].max().strftime('%Y-%m-%d'),
        'reference_date': reference_date.strftime('%Y-%m-%d'),
        'rfm_customers': int(len(rfm)),
        'recommendation_sample_customers': len(samples[:5]),
        'product_overlap': int((merged_products['source_status']=='both').sum()),
        'product_database_only': int((merged_products['source_status']=='database_only').sum()),
        'product_catalog_only': int((merged_products['source_status']=='catalog_only').sum()),
        'iqr_lower': float(lower), 'iqr_upper': float(upper),
    }
    (PROCESSED/'metrics.json').write_text(json.dumps(metrics, indent=2),encoding='utf-8')

    dataframes = {
        'customers':integrated_customers,'products':merged_products,'orders':orders,'order_items':order_items_clean,'reviews':reviews,'sessions':sessions,
        'legacy':legacy_dedup,'rfm':rfm,'segment_summary':segment_summary,'monthly':monthly_insight,'seasonality':seasonality,
        'category_profit':category_profit,'rating_repeat':rating_repeat,'device_country':device_country,'forecast':forecast_df,
        'stockout':stockout,'top5_stockout':top5_stockout,'dq_impact':dq_impact,'data_quality':data_quality,
        'recommendations':recommendations,'weekly_active':weekly_active,
    }
    return Results(metrics,sql_outputs,dataframes)


def save_plot(fig, filename):
    path=FIGURES/filename
    fig.tight_layout()
    fig.savefig(path,dpi=180,bbox_inches='tight')
    plt.close(fig)
    return path


import matplotlib.pyplot as plt
import seaborn as sns
import numpy as np

def create_figures(res: Results):
    # ==========================================
    # 🎨 GLOBAL STYLING SETUP FOR EXECUTIVE LOOK
    # ==========================================
    plt.style.use('seaborn-v0_8-whitegrid')
    plt.rcParams.update({
        'font.size': 10,
        'axes.labelsize': 11,
        'axes.titlesize': 13,
        'axes.titleweight': 'bold',
        'xtick.labelsize': 9,
        'ytick.labelsize': 9,
        'figure.dpi': 300,
        'grid.alpha': 0.3,
        'grid.linestyle': '--'
    })
    
    PRIMARY_COLOR = '#1f77b4'   # Corporate Blue
    ACCENT_COLOR = '#ff7f0e'    # Highlight Orange
    SUCCESS_COLOR = '#2ca02c'   # Green
    DANGER_COLOR = '#d62728'    # Red/Coral
    
    d = res.dataframes

    # ----------------------------------------------------
    # 1. RFM Segment Revenue
    # ----------------------------------------------------
    df_rfm = d['segment_summary'].sort_values('revenue')
    fig, ax = plt.subplots(figsize=(8, 5))
    bars = ax.barh(df_rfm['segment'], df_rfm['revenue'], color=PRIMARY_COLOR, edgecolor='none')
    ax.set_title('Revenue by RFM Customer Segment', pad=12)
    ax.set_xlabel('Net Revenue (USD)')
    ax.set_ylabel('Segment')
    ax.xaxis.set_major_formatter('${x:,.0f}')
    
    # Value Labels
    for bar in bars:
        width = bar.get_width()
        ax.annotate(f'${width:,.0f}',
                    xy=(width, bar.get_y() + bar.get_height() / 2),
                    xytext=(5, 0), textcoords="offset points",
                    ha='left', va='center', fontsize=9, fontweight='bold')
                    
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '01_rfm_segment_revenue.png')

    # ----------------------------------------------------
    # 2. Seasonality / Rolling Average
    # ----------------------------------------------------
    m_data = d['monthly']
    fig, ax = plt.subplots(figsize=(9, 5))
    ax.plot(m_data['month'], m_data['revenue'], marker='o', markersize=4, color='#A0AEC0', label='Monthly Revenue', linestyle='--')
    ax.plot(m_data['month'], m_data['rolling_3_month'], linewidth=2.5, color=PRIMARY_COLOR, label='3-Month Rolling Average')
    ax.set_title('Monthly Revenue and 3-Month Rolling Trend', pad=12)
    ax.set_ylabel('Net Revenue (USD)')
    ax.set_xlabel('Month')
    ax.yaxis.set_major_formatter('${x:,.0f}')
    plt.xticks(rotation=45)
    ax.legend(frameon=True)
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '02_revenue_seasonality.png')

    # ----------------------------------------------------
    # 3. Category Margin
    # ----------------------------------------------------
    cp = d['category_profit'].sort_values('effective_margin_percent')
    fig, ax = plt.subplots(figsize=(8, 5))
    bars = ax.barh(cp['category'], cp['effective_margin_percent'], color='#008080')
    ax.set_title('Effective Margin After Discounts, Returns, and Cost', pad=12)
    ax.set_xlabel('Effective Margin (%)')
    ax.set_ylabel('Category')
    
    for bar in bars:
        width = bar.get_width()
        ax.annotate(f'{width:.1f}%',
                    xy=(width, bar.get_y() + bar.get_height() / 2),
                    xytext=(5, 0), textcoords="offset points",
                    ha='left', va='center', fontsize=9)
                    
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '03_effective_margin_by_category.png')

    # ----------------------------------------------------
    # 4. Rating / Repeat Scatter
    # ----------------------------------------------------
    rr = d['rating_repeat']
    fig, ax = plt.subplots(figsize=(8, 5))
    ax.scatter(rr['average_rating'], rr['repeat_purchase_rate'] * 100, alpha=0.7, color=PRIMARY_COLOR, edgecolors='w', s=60)
    ax.set_title('Product Rating vs Repeat-Purchase Rate', pad=12)
    ax.set_xlabel('Average Valid Review Rating (1-5 Stars)')
    ax.set_ylabel('Repeat-Purchase Rate (%)')
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '04_rating_vs_repeat_purchase.png')

    # ----------------------------------------------------
    # 5. Device-Country Top 10
    # ----------------------------------------------------
    dc = d['device_country'].head(10).copy()
    dc['combination'] = dc['device'].str.title() + ' / ' + dc['country']
    dc = dc.sort_values('conversion_percent')
    
    fig, ax = plt.subplots(figsize=(9, 6))
    bars = ax.barh(dc['combination'], dc['conversion_percent'], color='#4C51BF')
    ax.set_title('Top 10 Device/Country 7-Day Conversion Rates', pad=12)
    ax.set_xlabel('Conversion Rate (%)')
    
    for bar in bars:
        width = bar.get_width()
        ax.annotate(f'{width:.2f}%',
                    xy=(width, bar.get_y() + bar.get_height() / 2),
                    xytext=(5, 0), textcoords="offset points",
                    ha='left', va='center', fontsize=8)
                    
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '05_engagement_conversion_device_country.png')

    # ----------------------------------------------------
    # 6. Revenue Forecast Next 2 Months
    # ----------------------------------------------------
    m, f = d['monthly'], d['forecast']
    fig, ax = plt.subplots(figsize=(9, 5))
    ax.plot(m['month'], m['revenue'], marker='o', markersize=3, color='#718096', label='Actual')
    ax.plot(m['month'], m['trend_fitted'], linestyle='--', color='#3182CE', label='Linear Trend')
    ax.plot(f['month'], f['forecast_revenue'], marker='s', markersize=6, color=DANGER_COLOR, label='Forecast')
    ax.fill_between(f['month'], f['lower_95'], f['upper_95'], color=DANGER_COLOR, alpha=0.15, label='95% Prediction Interval')
    
    ax.set_title('Revenue Regression & Two-Month Forecast', pad=12)
    ax.set_ylabel('Net Revenue (USD)')
    ax.set_xlabel('Month')
    ax.yaxis.set_major_formatter('${x:,.0f}')
    plt.xticks(rotation=45)
    ax.legend(loc='upper left', frameon=True)
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '06_revenue_forecast_next_2_months.png')

    # ----------------------------------------------------
    # 7. Stockout Risk Top 5
    # ----------------------------------------------------
    st = d['top5_stockout'].sort_values('stockout_probability')
    fig, ax = plt.subplots(figsize=(9, 5))
    bars = ax.barh(st['product_name'], st['stockout_probability'] * 100, color=DANGER_COLOR)
    ax.set_title('Top 5 Simulated 30-Day Stockout Risks', pad=12)
    ax.set_xlabel('Stockout Probability (%)')
    
    for bar in bars:
        width = bar.get_width()
        ax.annotate(f'{width:.1f}%',
                    xy=(width, bar.get_y() + bar.get_height() / 2),
                    xytext=(5, 0), textcoords="offset points",
                    ha='left', va='center', fontsize=9, fontweight='bold')
                    
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '07_stockout_risk_top5.png')

    # ----------------------------------------------------
    # 8. Data Quality Revenue Impact Comparison
    # ----------------------------------------------------
    dq = d['dq_impact'].sort_values('raw_revenue', ascending=False)
    x = np.arange(len(dq))
    w = 0.35
    
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.bar(x - w/2, dq['raw_revenue'], width=w, label='Raw-Data', color='#E53E3E')
    ax.bar(x + w/2, dq['cleaned_revenue'], width=w, label='Data Cleaned ', color=SUCCESS_COLOR)
    
    ax.set_xticks(x)
    ax.set_xticklabels(dq['category'], rotation=25, ha='right')
    ax.set_title('Impact of Outlier Cleaning on Category Revenue', pad=12)
    ax.set_ylabel('Revenue (USD)')
    ax.yaxis.set_major_formatter('${x:,.0f}')
    ax.legend(frameon=True)
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '08_data_quality_impact.png')

    # ----------------------------------------------------
    # 9. Data Quality Issue Counts
    # ----------------------------------------------------
    dqsum = d['data_quality'].copy()
    dqsum = dqsum[dqsum['before_count'] > 0].sort_values('before_count')
    
    fig, ax = plt.subplots(figsize=(9, 5))
    bars = ax.barh(dqsum['issue'], dqsum['before_count'], color='#DD6B20')
    ax.set_title('Data-Quality Issues Identified Across Pipelines', pad=12)
    ax.set_xlabel('Affected Records Count')
    
    for bar in bars:
        width = bar.get_width()
        ax.annotate(f'{width:,.0f}',
                    xy=(width, bar.get_y() + bar.get_height() / 2),
                    xytext=(5, 0), textcoords="offset points",
                    ha='left', va='center', fontsize=9)
                    
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '09_data_quality_issue_counts.png')

    # ----------------------------------------------------
    # 10. Product Source Overlap
    # ----------------------------------------------------
    src = d['products']['source_status'].value_counts()
    fig, ax = plt.subplots(figsize=(7, 5))
    bars = ax.bar(src.index.astype(str), src.values, color='#319795', width=0.5)
    ax.set_title('Product Catalog Source Reconciliation', pad=12)
    ax.set_ylabel('SKU Count')
    ax.set_xlabel('Source Status')
    
    for bar in bars:
        height = bar.get_height()
        ax.annotate(f'{height:,.0f}',
                    xy=(bar.get_x() + bar.get_width() / 2, height),
                    xytext=(0, 3), textcoords="offset points",
                    ha='center', va='bottom', fontsize=9)
                    
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '10_product_source_overlap.png')

    # ----------------------------------------------------
    # 11. Weekly Active Purchasing Customers
    # ----------------------------------------------------
    fig, ax = plt.subplots(figsize=(9, 5))
    ax.plot(d['weekly_active']['order_date'], d['weekly_active']['weekly_active_customers'], color='#805AD5', linewidth=2)
    ax.set_title('Weekly Active Purchasing Unique Customers', pad=12)
    ax.set_ylabel('Active Customer Count')
    ax.set_xlabel('Week')
    plt.xticks(rotation=30)
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '11_weekly_active_customers.png')

    # ----------------------------------------------------
    # 12. Month-of-Year Seasonality
    # ----------------------------------------------------
    month_names = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
    seas = d['seasonality'].sort_values('month_number')
    
    fig, ax = plt.subplots(figsize=(9, 5))
    bars = ax.bar(month_names, seas['revenue'], color='#2B6CB0', width=0.6)
    ax.set_title('Average Revenue Breakdown by Calendar Month', pad=12)
    ax.set_ylabel('Average Revenue (USD)')
    ax.set_xlabel('Calendar Month')
    ax.yaxis.set_major_formatter('${x:,.0f}')
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '12_average_revenue_by_calendar_month.png')

    # ----------------------------------------------------
    # 13. Return Rate by Category (SQL Query 4 Result)
    # ----------------------------------------------------
    q4 = res.sql_outputs['query_04'].sort_values('return_rate_percent')
    fig, ax = plt.subplots(figsize=(8, 5))
    bars = ax.barh(q4['category'], q4['return_rate_percent'], color='#C53030')
    ax.set_title('Negative-Quantity Return Rate by Category (SQL Analysis)', pad=12)
    ax.set_xlabel('Return Line Item Share (%)')
    
    for bar in bars:
        width = bar.get_width()
        ax.annotate(f'{width:.2f}%',
                    xy=(width, bar.get_y() + bar.get_height() / 2),
                    xytext=(5, 0), textcoords="offset points",
                    ha='left', va='center', fontsize=9)
                    
    sns.despine(top=True, right=True)
    plt.tight_layout()
    save_plot(fig, '13_return_rate_by_category.png')


def run():
    required = [DB_PATH, LEGACY_PATH, CATALOG_PATH]
    missing = [str(p) for p in required if not p.exists()]
    if missing:
        raise FileNotFoundError("Missing raw input files: " + ", ".join(missing))
    result = run_analysis()
    create_figures(result)
    print(json.dumps(result.metrics, indent=2))
    print("Pipeline completed. Outputs are in data/processed and figures.")
    return result


if __name__ == "__main__":
    run()
