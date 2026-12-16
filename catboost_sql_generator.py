# todo:
# - think of a flexible way to enable diverse and user-defined smoothing functions
# - for efficiency: research a way for inductive calculation of the weighted averages, instead of repeated full calculations for each record

import textwrap
from typing import Dict, List, Optional, Any, Callable

class CatBoostSQLEncoder:
    """
    Generates SQL queries for CatBoost-style target encoding with time decay 
    and smoothing for hierarchical categories.
    """

    class SqlTemplates:
        """Container for SQL query templates used in CatBoost encoding."""
        
        # Template for base and historical data CTEs
        BASE_CTES = """
        base_data AS (
        {base_query}
        ),
        \nhistorical_data AS (
        {history_query}
        )
        """

        # Template for encoding CTE
        ENCODE_CTE = """
        {encode_cte_name} AS (
            SELECT {select_index_cols}, a.weighted_target_sum, a.total_weight_sum, 
            -- Calculate the raw weighted average for this category instance
            weighted_target_sum/NULLIF(total_weight_sum, 0) AS weighted_target_avg 
            FROM (
                SELECT
                    t1.{base_record_date_col}{select_cat_cols},
                    -- Calculate sum of weighted targets based on time decay
                    SUM(t2.{hist_target_col} * EXP(-CAST({decay_factor} AS FLOAT) * (DATEDIFF(day, t2.{hist_record_date_col}, t1.{base_record_date_col})))) AS weighted_target_sum,
                    -- Calculate sum of weights based on time decay
                    SUM(EXP(-CAST({decay_factor} AS FLOAT) * (DATEDIFF(day, t2.{hist_record_date_col}, t1.{base_record_date_col})))) AS total_weight_sum
                FROM
                    (SELECT DISTINCT {base_record_date_col}{select_cat_cols} FROM base_data t1) t1
                LEFT JOIN
                    historical_data t2 ON {join_by_cat}
                    -- Ensure historical data precedes the current record's date
                    t2.{hist_target_date_col} < t1.{base_record_date_col}
                    -- Limit historical data to the lookback window
                    AND t2.{hist_record_date_col} >= DATEADD(day, -{days_back}, t1.{base_record_date_col})
                GROUP BY
                    t1.{base_record_date_col}{select_cat_cols}
            ) a
            JOIN base_data b ON {join_by_cat2}
                 a.{base_record_date_col}=b.{base_record_date_col}
        )
        """

        # Template for smoothing CTE
        SMOOTH_CTE = """
        {smooth_cte_name} AS (
            SELECT
                {select_index_cols},
                /* Calculate the final smoothed encoded value */
                CASE
                    /* Case 1: No relevant historical data */
                    WHEN prev.{encoded_value} IS NULL OR {prior_weight}=0 THEN curr.{curr_encoded_value}

                    /* Case 2: Historical data exists, apply smoothing */
                    ELSE {smoothing_part}
                END AS smoothed_encoded_value
            FROM
                {encode_cte_name} curr
            LEFT JOIN
                {last_smooth_cte_name} prev ON {join_by_cols}
        )
        """
        
        # Templates for different smoothing methods
        SMOOTHING_TEMPLATES = {
            'weights': """(COALESCE(curr.weighted_target_sum, 0) + (CAST({prior_weight} AS FLOAT) * COALESCE(prev.{encoded_value}, 0.0)))
                          /
                          (COALESCE(curr.total_weight_sum, 0) + CAST({prior_weight} AS FLOAT))""",
            
            'complement': """CASE WHEN {prior_weight} > COALESCE(curr.total_weight_sum, 0) 
                              THEN (COALESCE(curr.weighted_target_sum, 0) + (CAST({prior_weight} AS FLOAT) - COALESCE(curr.total_weight_sum, 0)) * COALESCE(prev.{encoded_value}, 0.0))
                                   /
                                   CAST({prior_weight} AS FLOAT) 
                              ELSE curr.weighted_target_avg 
                              END""",
            
            'None': "curr.weighted_target_avg"
        }

        # Template for final query
        FINAL_QUERY = """SELECT a.*, b.{encoded_value} AS {hierarchy_name}Encoding 
                          FROM base_data a 
                          LEFT JOIN {last_smooth_cte_name} b 
                          ON {join_by_cols}"""

    def __init__(self, 
                 default_decay_factor: float = 0.005, 
                 default_days_back: int = 100, 
                 default_prior_weight: float = 10, 
                 default_smooth_type: str = 'weights'):
        """
        Initializes the CatBoostSQLEncoder with default parameters.

        Args:
            default_decay_factor: Default decay factor for exponential time weighting.
            default_days_back: Default number of days back to look for historical data.
            default_prior_weight: Default prior weight for smoothing.
            default_smooth_type: Default smoothing type ('weights', 'complement', or 'None').
        """
        self.default_decay_factor = default_decay_factor
        self.default_days_back = default_days_back
        self.default_prior_weight = default_prior_weight
        self.default_smooth_type = default_smooth_type

    @staticmethod
    def _select_cols(tab: str, cols: List[str]) -> str: 
        return ", ".join([f"{tab}.{col}" for col in cols])

    @staticmethod
    def _join_by_cols(tab1: str, tab2: str, cols: List[str]) -> str: 
        return " AND ".join([f"{tab1}.{col}={tab2}.{col}" for col in cols])

    def generate_sql(
        self,
        base_query: str, 
        history_query: str, 
        base_record_date_col: str, 
        hist_record_date_col: str, 
        hist_target_date_col: str, 
        hist_target_col: str, 
        levels_params: Dict[str, Dict[str, Any]], 
        index_cols: List[str], 
        hierarchy_name: str = ''
    ) -> str:
        """
        Generates a SQL query with CTEs for CatBoost-style target encoding
        with time decay and smoothing for hierarchical categories.

        Args:
            base_query: SQL query to fetch records to be encoded.
            history_query: SQL query to fetch historical target data.
            base_record_date_col: Column name for record date in base_query.
            hist_record_date_col: Column name for record date in history_query.
            hist_target_date_col: Column name for target date in history_query.
            hist_target_col: Column name for target value in history_query.
            levels_params: Dictionary with parameters for each category level.
            index_cols: List of column names to use as index for joins.
            hierarchy_name: Optional name for the hierarchy.

        Returns:
            A formatted SQL query string with CTEs for encoding.
        """
        ctes = []
        
        # Add base CTEs for data sources
        base_ctes_sql = self.SqlTemplates.BASE_CTES.format(
            base_query=base_query,
            history_query=history_query
        )
        ctes.append(textwrap.dedent(base_ctes_sql).strip())
        
        # Track state through iterations
        last_smooth_cte_name = ""
        encoded_value = ""
        
        # Process each level in the hierarchy
        for i, level in enumerate(levels_params):
            level_ctes_info = self._process_hierarchy_level(
                level=level,
                level_index=i,
                level_params=levels_params[level],
                index_cols=index_cols,
                base_record_date_col=base_record_date_col,
                hist_record_date_col=hist_record_date_col,
                hist_target_date_col=hist_target_date_col,
                hist_target_col=hist_target_col,
                last_smooth_cte_name=last_smooth_cte_name if i > 0 else None,
                encoded_value=encoded_value if i > 0 else None
            )
            
            # Add CTEs from this level to the collection
            ctes.extend(level_ctes_info['ctes'])
            
            # Update state for the next iteration
            last_smooth_cte_name = level_ctes_info['last_cte_name']
            encoded_value = level_ctes_info['encoded_value']
        
        # Assemble the final query
        final_query = "WITH\n" + ",\n\n".join(ctes)
        
        # Add the final SELECT statement
        final_query += "\n\n" + self.SqlTemplates.FINAL_QUERY.format(
            encoded_value=encoded_value,
            hierarchy_name=hierarchy_name,
            last_smooth_cte_name=last_smooth_cte_name,
            join_by_cols=self._join_by_cols("a", "b", index_cols)
        )
        
        return final_query

    def _process_hierarchy_level(
        self,
        level: str,
        level_index: int,
        level_params: Dict[str, Any],
        index_cols: List[str],
        base_record_date_col: str,
        hist_record_date_col: str,
        hist_target_date_col: str,
        hist_target_col: str,
        last_smooth_cte_name: Optional[str],
        encoded_value: Optional[str]
    ) -> Dict[str, Any]:
        """Process a single level in the category hierarchy."""
        result_ctes = []
        
        # Get parameters for this level
        cat_cols = level_params.get('category_cols', [])
        decay_factor = level_params.get('DecayFactor', self.default_decay_factor)
        days_back = level_params.get('DaysBack', self.default_days_back)
        
        # --- Encode CTE: Calculate weighted sums and average for the level ---
        encode_cte_name = f"encode_{level}"
        
        # Handle category columns in SQL
        select_cat_cols_str = ", " + self._select_cols("t1", cat_cols) if cat_cols else ""
        join_by_cat_str = self._join_by_cols("t1", "t2", cat_cols) + " AND " if cat_cols else ""
        join_by_cat2_str = self._join_by_cols("a", "b", cat_cols) + " AND" if cat_cols else ""
        select_index_cols_str = self._select_cols("b", index_cols)

        # Format the encoding CTE
        encode_sql = self.SqlTemplates.ENCODE_CTE.format(
            encode_cte_name=encode_cte_name,
            base_record_date_col=base_record_date_col,
            select_cat_cols=select_cat_cols_str,
            hist_target_col=hist_target_col,
            decay_factor=decay_factor,
            hist_record_date_col=hist_record_date_col,
            join_by_cat=join_by_cat_str,
            hist_target_date_col=hist_target_date_col,
            days_back=days_back,
            join_by_cat2=join_by_cat2_str,
            select_index_cols=select_index_cols_str
        )
        
        result_ctes.append(textwrap.dedent(encode_sql).strip())
        
        # For the first level, no smoothing is needed
        if level_index == 0:
            return {
                'ctes': result_ctes,
                'last_cte_name': encode_cte_name,
                'encoded_value': 'weighted_target_avg'
            }
        
        # --- Smooth CTE: Apply smoothing to the calculated weighted average ---
        prior_weight = float(level_params.get('PriorWeight', self.default_prior_weight))
        smooth_type = level_params.get('SmoothType', self.default_smooth_type)
        smooth_cte_name = f"smooth_{level}"
        
        # Format the smoothing expression based on the smoothing type
        smoothing_template = self.SqlTemplates.SMOOTHING_TEMPLATES.get(smooth_type, self.SqlTemplates.SMOOTHING_TEMPLATES['weights'])
        smoothing_part = smoothing_template.format(
            prior_weight=prior_weight,
            encoded_value=encoded_value # This is the encoded value from the PREVIOUS level's smooth CTE
        )
        
        # Format the smoothing CTE
        smooth_sql = self.SqlTemplates.SMOOTH_CTE.format(
            smooth_cte_name=smooth_cte_name,
            select_index_cols=self._select_cols("curr", index_cols),
            encoded_value=encoded_value,
            prior_weight=prior_weight,
            curr_encoded_value='weighted_target_avg', # This is the current level's raw encoding
            smoothing_part=smoothing_part,
            encode_cte_name=encode_cte_name, # Current level's encode CTE
            last_smooth_cte_name=last_smooth_cte_name, # Previous level's smooth CTE
            join_by_cols=self._join_by_cols("curr", "prev", index_cols)
        )
        
        result_ctes.append(textwrap.dedent(smooth_sql).strip())
        
        return {
            'ctes': result_ctes,
            'last_cte_name': smooth_cte_name,
            'encoded_value': 'smoothed_encoded_value'
        }

# Example Usage (optional, for testing or demonstration):
if __name__ == '__main__':
    # Define some example parameters
    base_query_example = "SELECT id, category_a, category_b, record_date FROM my_base_table"
    history_query_example = "SELECT id, target_value, record_date, target_date FROM my_history_table"
    
    levels_params_example = {
        "level1_cat_a": {
            "category_cols": ["category_a"],
            "DecayFactor": 0.01,
            "DaysBack": 90,
            "PriorWeight": 5,
            "SmoothType": "weights"
        },
        "level2_cat_a_b": {
            "category_cols": ["category_a", "category_b"],
            # Uses default DecayFactor, DaysBack, PriorWeight, SmoothType from encoder instance
        }
    }
    
    index_cols_example = ["id"]

    # Instantiate the encoder with default settings
    encoder = CatBoostSQLEncoder(
        default_decay_factor=0.005,
        default_days_back=180,
        default_prior_weight=10,
        default_smooth_type='complement'
    )

    # Generate the SQL query
    sql_query = encoder.generate_sql(
        base_query=base_query_example,
        history_query=history_query_example,
        base_record_date_col="record_date",
        hist_record_date_col="record_date",
        hist_target_date_col="target_date",
        hist_target_col="target_value",
        levels_params=levels_params_example,
        index_cols=index_cols_example,
        hierarchy_name="MyHierarchy"
    )

    print("Generated SQL Query:\n")
    print(sql_query)


from sklearn.base import BaseEstimator, TransformerMixin
import pandas as pd
import uuid

class SKCatBoostSQLEncoder(BaseEstimator, TransformerMixin):
    """
    A scikit-learn compatible transformer that wraps CatBoostSQLEncoder
    to perform CatBoost-style target encoding using SQL.

    This transformer filters a user-provided base_query using index columns 
    from the input DataFrame X. The filtered base_query is then used for SQL-based encoding.
    It allows hyperparameter tuning of parameters nested within levels_params.
    """
    def __init__(self,
                 base_query: str, # User-provided SQL for the full base dataset
                 history_query: str,
                 base_record_date_col: str,
                 hist_record_date_col: str,
                 hist_target_date_col: str,
                 hist_target_col: str,
                 levels_params: Dict[str, Dict[str, Any]],
                 index_cols: List[str],
                 execute_query_func: Callable, # Function signature: (query_string: str, **kwargs) -> pd.DataFrame
                 upload_df_func: Callable, # Function signature: (df: pd.DataFrame, table_name: str, **kwargs) -> None
                 hierarchy_name: str = 'CustomHierarchy',
                 cols_to_drop: Optional[List[str]] = None,
                 temp_table_name_prefix: str = "sk_catboost_temp_idx_",
                 execute_query_kwargs: Optional[dict] = None,
                 upload_df_kwargs: Optional[dict] = None,
                 ):
        
        self.base_query = base_query
        self.history_query = history_query
        self.base_record_date_col = base_record_date_col
        self.hist_record_date_col = hist_record_date_col
        self.hist_target_date_col = hist_target_date_col
        self.hist_target_col = hist_target_col
        self.levels_params = levels_params
        self.index_cols = index_cols
        self.execute_query_func = execute_query_func
        self.upload_df_func = upload_df_func
        self.hierarchy_name = hierarchy_name
        self.cols_to_drop = cols_to_drop if cols_to_drop is not None else []
        self.temp_table_name_prefix = temp_table_name_prefix
        self.execute_query_kwargs = execute_query_kwargs if execute_query_kwargs is not None else {}
        self.upload_df_kwargs = upload_df_kwargs if upload_df_kwargs is not None else {}

        self.sql_encoder_ = CatBoostSQLEncoder()

    def fit(self, X: pd.DataFrame, y=None):
        """
        Validates input DataFrame X. Ensures index_cols are present.
        """
        if not isinstance(X, pd.DataFrame):
            raise ValueError("Input X must be a pandas DataFrame.")
        
        for col in self.index_cols:
            if col not in X.columns:
                raise ValueError(f"Index column '{col}' not found in input DataFrame X columns: {X.columns.tolist()}")
        
        # Further validation could ensure that base_query is a string, etc.
        # And that columns mentioned in levels_params, base_record_date_col are in the base_query
        # (though this is harder to check without executing a part of base_query)
        return self

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        """
        Transforms the input DataFrame X by:
        1. Uploading index_cols from X to a temporary database table.
        2. Filtering self.base_query by joining with this temporary table.
        3. Generating and executing a SQL query for CatBoost encoding on the filtered base_query.
        4. Merging the encoding result back to X.
        5. Dropping specified columns.
        6. Cleaning up the temporary table.
        """
        if not isinstance(X, pd.DataFrame):
            raise ValueError("Input X to transform must be a pandas DataFrame with named columns.")

        for col in self.index_cols: # Re-check for safety, though fit should catch it
            if col not in X.columns:
                raise ValueError(f"Index column '{col}' not found in input DataFrame X for transform: {X.columns.tolist()}")

        unique_id = str(uuid.uuid4()).replace('-', '_')
        temp_index_table_name = f"{self.temp_table_name_prefix}{unique_id}"
        # Add scheme prefix to the table name if provided in upload_df_kwargs
        if 'scheme' in self.upload_df_kwargs:
            temp_index_table_name = f"{self.upload_df_kwargs['scheme']}.{temp_index_table_name}"
        
        # 1. Upload index_cols from X to a temporary table
        index_df = X[self.index_cols].copy()
        # Ensure no duplicate indices are uploaded if X might have them,
        # as it could affect join cardinality depending on DB.
        index_df = index_df.drop_duplicates()

        try:
            print(f"Uploading index columns to temporary table {temp_index_table_name}...")
            self.upload_df_func(index_df, table_name=temp_index_table_name, **self.upload_df_kwargs)

            # 2. Construct the base_query for the SQL encoder by filtering the user's base_query
            join_conditions = " AND ".join([f"bq.\"{col}\" = ti.\"{col}\"" for col in self.index_cols])
            
            # Select all columns from the original base_query after filtering
            # Ensure base_query is treated as a subquery.
            # Also ensure index_cols from the temp_index_table don't clash if they are also in base_query,
            # though SQL standard join behavior should handle this with qualified names.
            # The CatBoostSQLEncoder expects all its needed columns (index, date, cats) from this query.
            base_query_for_sql_encoder = f"""
                SELECT bq.*
                FROM (
                {self.base_query}
                ) AS bq
                INNER JOIN {temp_index_table_name} AS ti ON {join_conditions}
            """
            # The alias for the outermost query for generate_sql is handled internally by CatBoostSQLEncoder's templates.
            # So, base_query_for_sql_encoder should just be the SELECT statement.

            # 3. Generate and execute SQL for CatBoost encoding
            full_sql_query = self.sql_encoder_.generate_sql(
                base_query=base_query_for_sql_encoder, # This is now a string representing a SELECT query
                history_query=self.history_query,
                base_record_date_col=self.base_record_date_col,
                hist_record_date_col=self.hist_record_date_col,
                hist_target_date_col=self.hist_target_date_col,
                hist_target_col=self.hist_target_col,
                levels_params=self.levels_params,
                index_cols=self.index_cols, # These are the columns to join the final encoding back on
                hierarchy_name=self.hierarchy_name
            )
            
            print("Executing SQL query for CatBoost encoding...")
            encoded_df = self.execute_query_func(full_sql_query, **self.execute_query_kwargs)
            
            # 4. Merge encoding result back to X
            new_encoding_col_name = f"{self.hierarchy_name}Encoding"
            # encoded_df should contain index_cols and new_encoding_col_name
            cols_to_merge_from_encoded = self.index_cols + [new_encoding_col_name]

            if not all(c in encoded_df.columns for c in cols_to_merge_from_encoded):
                # Attempt to infer actual index columns if casing or quoting differs, or log detailed error
                actual_encoded_cols = encoded_df.columns.tolist()
                missing_expected = [c for c in cols_to_merge_from_encoded if c not in actual_encoded_cols]
                raise RuntimeError(
                    f"Generated SQL query did not return expected columns for merging. "
                    f"Expected: {cols_to_merge_from_encoded}, Got: {actual_encoded_cols}. Missing: {missing_expected}. "
                    f"SQL Query was: {full_sql_query[:1000]}..." # Log part of the query
                )

            X_transformed = X.copy()
            if new_encoding_col_name in X_transformed.columns:
                 X_transformed = X_transformed.drop(columns=[new_encoding_col_name]) # Avoid duplicate col if X is re-transformed

            X_transformed = pd.merge(X_transformed, encoded_df[cols_to_merge_from_encoded], on=self.index_cols, how='left')

            # 5. Drop specified columns
            actual_cols_to_drop = set()
            if "index_cols" in self.cols_to_drop:
                actual_cols_to_drop.update(self.index_cols)
            
            if "categorical_cols" in self.cols_to_drop:
                original_categorical_cols = set()
                if self.levels_params:
                    for params_dict in self.levels_params.values():
                        if 'category_cols' in params_dict and isinstance(params_dict['category_cols'], list):
                            original_categorical_cols.update(params_dict['category_cols'])
                actual_cols_to_drop.update(original_categorical_cols)
            
            for col_name in self.cols_to_drop:
                if col_name not in ["index_cols", "categorical_cols"]:
                    actual_cols_to_drop.add(col_name)
            
            # Drop only columns that actually exist in the DataFrame
            cols_to_remove_present_in_df = [col for col in actual_cols_to_drop if col in X_transformed.columns]
            if cols_to_remove_present_in_df:
                X_transformed = X_transformed.drop(columns=cols_to_remove_present_in_df)
            
            return X_transformed

        finally:
            # 6. Clean up temporary table
            try:
                print(f"Dropping temporary table {temp_index_table_name}...")
                self.execute_query_func(f"DROP TABLE IF EXISTS {temp_index_table_name}", **self.execute_query_kwargs)
            except Exception as e:
                print(f"Warning: Could not drop temporary table {temp_index_table_name}. Error: {e}")
