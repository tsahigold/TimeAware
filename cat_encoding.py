# Databricks notebook source
# MAGIC %md
# MAGIC # CatBoost-style SQL Target Encoding Generator
# MAGIC
# MAGIC This notebook implements a SQL query generator that creates CatBoost-style target encoding with time decay and hierarchical smoothing for categorical variables.
# MAGIC
# MAGIC The core logic for generating the SQL queries below is encapsulated in the `catboost_sql_generator` module.

# COMMAND ----------

from catboost_sql_generator import SKCatBoostSQLEncoder

# COMMAND ----------

# MAGIC %md
# MAGIC ## Example Usage
# MAGIC
# MAGIC Below is an example of how to use the CatBoost SQL generator:

# COMMAND ----------

# MAGIC %md
# MAGIC ### panel

# COMMAND ----------

panel = harel_ds.sql.read_query_string('''select mispar_erua, cast(cast(date_divuach as varchar) as datetime2) as record_date,
           SOCHEN_MEKORI,
           Ezor_Raash_Rechush 
           from deloitte_analytics.home_claims_new.panel''')

# COMMAND ----------

# MAGIC %md
# MAGIC ## SKCatBoostSQLEncoder instantiation

# COMMAND ----------

# MAGIC %md
# MAGIC ### params

# COMMAND ----------

# Define the index columns and hierarchical level parameters
index_cols = ['mispar_erua', 'record_date']

levels_params = {
    'category1': {},  # No category columns, calculate global average
    'category2': {
        'category_cols': ['SOCHEN_MEKORI'], 
        'PriorWeight': 20.0,
        'DecayFactor': 0.004,
        'DaysBack': 100,
        'SmoothType': 'weights'
    },
    'category3': {
        'category_cols': ['Ezor_Raash_Rechush','SOCHEN_MEKORI'], 
        'PriorWeight': 10.0, 
        'DaysBack': 365,
        'SmoothType': 'weights'
    }
    }

# COMMAND ----------

# MAGIC %md
# MAGIC ### queries

# COMMAND ----------

# Define sample queries and parameters
base_query = '''SELECT mispar_erua,
           cast(cast(date_divuach as varchar) as datetime2) as record_date,
           SOCHEN_MEKORI,
           Ezor_Raash_Rechush
    FROM deloitte_analytics.home_claims_new.panel
    where try_cast(cast(date_divuach as varchar) as datetime2) is not null
'''

history_query = '''select distinct
a.tvia, 
a.mispar_erua,
a.Polisa_ID,
trim(de.Erua_Name) Erua_Name,
a.Tovea_Date_Open,
try_cast(cast(a.date_divuach as varchar) as datetime2) as record_date,
case when d.Hibr_Desc in ('דחיה','הודעת תשלום חלקי') 
        then 1.0 when d.Hibr_Desc='הודעת תשלום' then 0.0 end as target,
try_cast(cast(d.hibr_date as varchar) as datetime2) as target_date,
a.AnafMischari_ID,
cp.SOCHEN_MEKORI,
d.Ktovet_Rechush,
d.City_Rechush,
d.Ezor_Raash_Rechush,
d.mikud_rechush
from
Harel_DWH.dbo.Dwh_Dim_TviotNezakim a
join harel_dwh.[dbo].[DWH_DIM_HAFAKA_COTERET_POLISA] cp
on a.Polisa_ID=cp.POLISA and a.AnafMischari_ID=cp.ANAF
and a.Makor = cp.Makor
and a.Lider_ID=cp.LIDER
and a.Ratz=cp.RATZ
and cp.sug_bitul_desc!='ביטול מתחילה'
left join Harel_DWH.dbo.Dwh_Dim_Eruim de
on a.Erua_ID=de.Erua_ID
join Harel_DWH.dbo.Dwh_Dim_NigreretTovea d
on a.MisparTovea_Calc=d.Mispar_Tovea_Calc
left join [Harel_DWH].[dbo].[Dwh_Dim_Sochnim] soch on cp.SOCHEN_MEKORI=soch.Sochen_ID
--and cast(Tovea_Date_Open as varchar)<dateadd(month,-2,getdate())
--and b.Anaf_AL_Name='דירות'
where a.AnafMischari_ID in (68,70,72,77,601,602,604,605,614,615) --90 excluded
--and sp.SugPolisa_Teur='דירה'
and a.Erua_ID not in (111,310)
and a.SugRechush not in (34,374,99,998,134,370,997,372)
and a.SugTovea_ID=14
and d.Hibr_Desc in ('דחיה','הודעת תשלום חלקי','הודעת תשלום')
and try_cast(cast(a.date_divuach as varchar) as datetime2) is not null
and try_cast(cast(d.hibr_date as varchar) as datetime2) is not null
'''

# COMMAND ----------

# MAGIC %md
# MAGIC ### actual instantiation

# COMMAND ----------

read_query_string = lambda query: query # Placeholder for actual query execution function
upload_df = lambda df, table_name: print(f"Uploading DataFrame to {table_name}") # Placeholder for actual DataFrame upload function

# COMMAND ----------

skencoder = SKCatBoostSQLEncoder(
    base_query=base_query,
    history_query=history_query,
    base_record_date_col="record_date",
    hist_record_date_col="record_date",
    hist_target_date_col="target_date",
    hist_target_col="target",
    levels_params=levels_params,
    index_cols=index_cols,
    execute_query_func=read_query_string,
    upload_df_func=upload_df,
    hierarchy_name='CustomHierarchy',
    cols_to_drop=None,
    temp_table_name_prefix="sk_catboost_temp_idx_",
    execute_query_kwargs={'engine': 'sql'},
    upload_df_kwargs={'engine': 'sql'},
)

# COMMAND ----------

# MAGIC %md
# MAGIC ## Encoding

# COMMAND ----------

panel_transformed = skencoder.fit_transform(panel)

# COMMAND ----------

panel_transformed

# COMMAND ----------

# MAGIC %md
# MAGIC ## under-the-hood generated query

# COMMAND ----------

from catboost_sql_generator import CatBoostSQLEncoder
# Instantiate the encoder with default settings
encoder = CatBoostSQLEncoder(
    default_decay_factor=0.005,
    default_days_back=90,
    default_prior_weight=10,
    default_smooth_type='weights'
)

# Generate the SQL query
sql_query = encoder.generate_sql(
    base_query=base_query,
    history_query=history_query,
    base_record_date_col="record_date",
    hist_record_date_col="record_date",
    hist_target_date_col="target_date",
    hist_target_col="target",
    levels_params=levels_params,
    index_cols=index_cols,
    hierarchy_name="MyHierarchy"
)

print("Generated SQL Query:\n")
print(sql_query)