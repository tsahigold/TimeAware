# SKCatBoostSQLEncoder

**CatBoost-style target encoding with time decay and hierarchical smoothing — computed entirely in SQL.**

SKCatBoostSQLEncoder generates SQL queries that perform dynamic, time-aware categorical feature encoding directly in the database. It wraps seamlessly into scikit-learn pipelines as a `BaseEstimator`/`TransformerMixin`.

---

## Key Features

### 🕐 Time-Weighted Averaging
Assigns greater importance to recent historical records using an exponential decay function, capturing evolving trends and seasonality.

### 🏗️ Hierarchical Smoothing
Smooths encodings across levels of a user-defined category hierarchy. For example, a *City*-level encoding can be smoothed with the *State* average, then the *Country* average — improving robustness for sparse or unseen categories.

### 🗄️ In-Database Computation
The entire encoding logic is translated into SQL CTEs. This means:
- Features are computed where the data lives — no need to pull everything into memory.
- You can leverage records, targets, and activities from **any** table or domain accessible via SQL, not just your training set.
- Scales to larger-than-memory datasets.

### 🔄 Continual (Dynamic) Encoding
Features are re-calculated from the latest historical data on every query execution, rather than relying on a statically fitted encoder. This mitigates **data drift**, handles **unseen categories**, and facilitates **domain adaptation**.

### ⏳ Delayed Ground Truth Support
Distinguishes between the **record date** (when the record was observed) and the **target date** (when the outcome became known). Only targets actually available at a given point in time are used — accurately reflecting real-world label delays.

### 🔀 Versatile Category Definition
Categories can be defined by single or multiple columns, enabling complex interaction features (e.g., *Region × Product_Type*).

---

## Installation

```bash
pip install -r requirements.txt
```

### Requirements
- Python ≥ 3.8
- pandas ≥ 1.3.0
- scikit-learn ≥ 1.0.0

---

## Quick Start

### 1. Define Parameters

```python
from catboost_sql_generator import SKCatBoostSQLEncoder

index_cols = ['record_id', 'record_date']

levels_params = {
    'global': {},  # No category columns → global average (base level)
    'by_agent': {
        'category_cols': ['agent_id'],
        'PriorWeight': 20.0,
        'DecayFactor': 0.004,
        'DaysBack': 100,
        'SmoothType': 'weights'
    },
    'by_region_agent': {
        'category_cols': ['region', 'agent_id'],
        'PriorWeight': 10.0,
        'DaysBack': 365,
        'SmoothType': 'weights'
    }
}
```

### 2. Instantiate the Encoder

```python
encoder = SKCatBoostSQLEncoder(
    base_query="SELECT record_id, record_date, agent_id, region FROM my_table",
    history_query="SELECT record_id, target, record_date, target_date, agent_id, region FROM my_history",
    base_record_date_col="record_date",
    hist_record_date_col="record_date",
    hist_target_date_col="target_date",
    hist_target_col="target",
    levels_params=levels_params,
    index_cols=index_cols,
    execute_query_func=my_query_executor,   # (query: str, **kwargs) -> pd.DataFrame
    upload_df_func=my_df_uploader,          # (df: pd.DataFrame, table_name: str, **kwargs) -> None
    hierarchy_name='AgentHierarchy',
)
```

### 3. Fit & Transform

```python
df_encoded = encoder.fit_transform(df)
```

The encoder uploads the index columns to a temporary table, generates and executes the full encoding SQL, merges results back into the DataFrame, and cleans up.

---

## How It Works

### Encoding Pipeline (per hierarchy)

```
┌─────────────┐     ┌─────────────┐     ┌─────────────┐
│  Global Avg  │────▶│ Smooth with │────▶│ Smooth with │────▶ Final Encoding
│  (base CTE)  │     │  Category₁  │     │  Category₂  │
└─────────────┘     └─────────────┘     └─────────────┘
```

1. **Base CTEs** — Load the records to encode and the historical target data.
2. **Encode CTE** (per level) — For each distinct category instance and record date, compute:
   - **Weighted target sum**: $\sum_{i} y_i \cdot e^{-\lambda \cdot \Delta t_i}$
   - **Total weight sum**: $\sum_{i} e^{-\lambda \cdot \Delta t_i}$
   - **Weighted average**: ratio of the above
3. **Smooth CTE** (per level ≥ 2) — Blend the current level's average with the previous (coarser) level using one of the available smoothing methods.
4. **Final SELECT** — Join the last smoothed CTE back to the base data.

### Smoothing Methods

| Method | Description |
|---|---|
| `weights` | Weighted blend: adds `PriorWeight × parent_avg` to the numerator and `PriorWeight` to the denominator. |
| `complement` | Uses the parent average only to fill the "gap" when the current level's total weight is below `PriorWeight`. |
| `None` | No smoothing — uses the raw weighted average from the current level. |

### Parameters (per hierarchy level)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `category_cols` | `list[str]` | `[]` | Column(s) defining the category for this level. |
| `DecayFactor` | `float` | `0.005` | λ in the exponential decay $e^{-\lambda \cdot \Delta t}$. |
| `DaysBack` | `int` | `100` | Maximum lookback window in days. |
| `PriorWeight` | `float` | `10.0` | Weight given to the parent level during smoothing. |
| `SmoothType` | `str` | `'weights'` | Smoothing method: `'weights'`, `'complement'`, or `'None'`. |

---

## Comparison with Other Methods

| Feature | Mean Encoding | Standard CatBoost | **SKCatBoostSQLEncoder** |
|---|---|---|---|
| Target leakage protection | Requires out-of-fold | Ordering-based | Historical-only by design |
| Dynamic re-encoding | ✗ | ✗ (static after fit) | ✔ (re-computed each run) |
| Time-weighted decay | ✗ | ✗ | ✔ (configurable λ) |
| Hierarchical smoothing | ✗ | Internal only | ✔ (user-defined hierarchy) |
| Delayed ground truth | ✗ | ✗ | ✔ (dual-timestamp) |
| Broader historical scope | Training set only | Training set only | Any SQL-accessible data |
| Larger-than-memory data | ✗ | ✗ | ✔ (in-database) |
| scikit-learn compatible | Varies | ✗ | ✔ (`fit` / `transform`) |

---

## Generating Raw SQL (without scikit-learn)

You can also use the lower-level `CatBoostSQLEncoder` class directly to generate and inspect the SQL:

```python
from catboost_sql_generator import CatBoostSQLEncoder

encoder = CatBoostSQLEncoder(
    default_decay_factor=0.005,
    default_days_back=90,
    default_prior_weight=10,
    default_smooth_type='weights'
)

sql = encoder.generate_sql(
    base_query="SELECT ...",
    history_query="SELECT ...",
    base_record_date_col="record_date",
    hist_record_date_col="record_date",
    hist_target_date_col="target_date",
    hist_target_col="target",
    levels_params=levels_params,
    index_cols=['record_id', 'record_date'],
    hierarchy_name="MyHierarchy"
)

print(sql)
```

---

## Project Structure

```
├── catboost_sql_generator.py   # Core module (CatBoostSQLEncoder + SKCatBoostSQLEncoder)
├── cat_encoding.ipynb          # Example notebook with end-to-end usage
├── requirements.txt            # Python dependencies
└── README.md
```

---

