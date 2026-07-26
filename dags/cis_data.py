from datetime import timedelta
import os

import pandas as pd
import psycopg2
import requests

from airflow import DAG
from airflow.operators.python import PythonOperator
from pendulum import datetime
from psycopg2.extras import execute_values
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


# ============================================================
# Настройки
# ============================================================

API_URL = "https://data360api.worldbank.org/data360/data"

COUNTRIES = [
    "RUS",  # Россия
    "BLR",  # Беларусь
    "KAZ",  # Казахстан
    "UZB",  # Узбекистан
    "KGZ",  # Кыргызстан
    "ARM",  # Армения
    "AZE",  # Азербайджан
    "MDA",  # Молдова
    "TJK",  # Таджикистан
]

INDICATORS = [
    "WB_WDI_SP_POP_TOTL",       # Население
    "WB_WDI_NY_GDP_MKTP_CD",    # ВВП в текущих долларах США
]

START_YEAR = 2010
END_YEAR = 2025

TARGET_SCHEMA = "worlddata"
TARGET_TABLE = "cis_indicators"


# ============================================================
# Подключение к PostgreSQL
# ============================================================

def get_postgres_connection():
    """
    Создаёт подключение к PostgreSQL.
    """

    return psycopg2.connect(
        host=os.getenv("POSTGRES_HOST", "db"),
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        database=os.getenv("POSTGRES_DB",'homelab'),
        user=os.getenv("POSTGRES_USER","ns"),
        password=os.getenv("POSTGRES_PASSWORD","ipn"),
    )


# ============================================================
# HTTP-сессия
# ============================================================

def create_http_session() -> requests.Session:
    """
    Создаёт HTTP-сессию с повторными попытками
    для временных сетевых ошибок и ошибок API.
    """

    retry_strategy = Retry(
        total=5,
        connect=5,
        read=5,
        status=5,
        backoff_factor=2,
        status_forcelist=[
            429,
            500,
            502,
            503,
            504,
        ],
        allowed_methods=frozenset(["GET"]),
        raise_on_status=False,
    )

    adapter = HTTPAdapter(
        max_retries=retry_strategy,
        pool_connections=5,
        pool_maxsize=5,
    )

    session = requests.Session()

    session.mount("https://", adapter)
    session.mount("http://", adapter)

    session.headers.update(
        {
            "Accept": "application/json",
            "User-Agent": "airflow-data360-loader/1.0",
        }
    )

    return session


# ============================================================
# Создание таблицы
# ============================================================

def create_table_if_not_exists():
    """
    Создаёт схему и таблицу для показателей стран СНГ.
    """

    create_table_sql = f"""
        CREATE SCHEMA IF NOT EXISTS {TARGET_SCHEMA};

        CREATE TABLE IF NOT EXISTS {TARGET_SCHEMA}.{TARGET_TABLE} (
            ref_area       VARCHAR(16)  NOT NULL,
            indicator      VARCHAR(128) NOT NULL,
            time_period    INTEGER      NOT NULL,
            obs_value      NUMERIC(30, 10),
            unit_measure   VARCHAR(32)  NOT NULL,
            unit_mult      INTEGER      NOT NULL,
            freq           VARCHAR(8)   NOT NULL,
            sex            VARCHAR(16)  NOT NULL,
            age            VARCHAR(32)  NOT NULL,
            urbanisation   VARCHAR(16)  NOT NULL,

            loaded_at      TIMESTAMPTZ NOT NULL
                           DEFAULT CURRENT_TIMESTAMP,

            CONSTRAINT uq_cis_indicators
            UNIQUE (
                ref_area,
                indicator,
                time_period,
                freq,
                sex,
                age,
                urbanisation
            )
        );

        CREATE INDEX IF NOT EXISTS ix_cis_indicators_country_year
            ON {TARGET_SCHEMA}.{TARGET_TABLE}
            (
                ref_area,
                time_period
            );

        CREATE INDEX IF NOT EXISTS ix_cis_indicators_indicator
            ON {TARGET_SCHEMA}.{TARGET_TABLE}
            (
                indicator
            );
    """

    conn = get_postgres_connection()

    try:
        with conn.cursor() as cur:
            cur.execute(create_table_sql)

        conn.commit()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


# ============================================================
# Получение данных из API
# ============================================================

def fetch_data360_data() -> pd.DataFrame:
    """
    Получает данные Data360 и преобразует их в DataFrame.
    """

    params = {
        "DATABASE_ID": "WB_WDI",
        "REF_AREA": ",".join(COUNTRIES),
        "INDICATOR": ",".join(INDICATORS),
        "timePeriodFrom": str(START_YEAR),
        "timePeriodTo": str(END_YEAR),
    }

    session = create_http_session()

    try:
        response = session.get(
            API_URL,
            params=params,
            timeout=(10, 120),
        )

        response.raise_for_status()

        json_data = response.json()

    finally:
        session.close()

    if isinstance(json_data, list):
        rows = json_data

    elif isinstance(json_data, dict):
        rows = (
            json_data.get("value")
            or json_data.get("data")
            or []
        )

    else:
        raise ValueError(
            f"Неожиданный формат ответа API: {type(json_data)}"
        )

    if not rows:
        raise ValueError(
            "Data360 API не вернул данные."
        )

    df = pd.json_normalize(rows)

    required_columns = [
        "REF_AREA",
        "INDICATOR",
        "TIME_PERIOD",
        "OBS_VALUE",
        "UNIT_MEASURE",
        "UNIT_MULT",
        "FREQ",
        "SEX",
        "AGE",
        "URBANISATION",
    ]

    missing_columns = [
        column
        for column in required_columns
        if column not in df.columns
    ]

    if missing_columns:
        raise ValueError(
            f"В ответе API отсутствуют столбцы: "
            f"{missing_columns}"
        )

    df = df[required_columns].copy()

    return df


# ============================================================
# Преобразование данных
# ============================================================

def transform_data(df: pd.DataFrame) -> pd.DataFrame:
    """
    Проверяет типы, удаляет некорректные и повторяющиеся строки.
    """

    df["TIME_PERIOD"] = pd.to_numeric(
        df["TIME_PERIOD"],
        errors="coerce",
    )

    df["OBS_VALUE"] = pd.to_numeric(
        df["OBS_VALUE"],
        errors="coerce",
    )

    df["UNIT_MULT"] = pd.to_numeric(
        df["UNIT_MULT"],
        errors="coerce",
    )

    # Строка без страны, показателя или года
    # не может быть корректно загружена.
    df = df.dropna(
        subset=[
            "REF_AREA",
            "INDICATOR",
            "TIME_PERIOD",
        ]
    ).copy()

    df["TIME_PERIOD"] = df["TIME_PERIOD"].astype(int)

    # UNIT_MULT обычно целое число.
    # Если API не передал значение, используем 0.
    df["UNIT_MULT"] = (
        df["UNIT_MULT"]
        .fillna(0)
        .astype(int)
    )

    # Убираем пробелы в строковых полях.
    string_columns = [
        "REF_AREA",
        "INDICATOR",
        "UNIT_MEASURE",
        "FREQ",
        "SEX",
        "AGE",
        "URBANISATION",
    ]

    for column in string_columns:
        df[column] = (
            df[column]
            .fillna("_Z")
            .astype(str)
            .str.strip()
        )

    unique_columns = [
        "REF_AREA",
        "INDICATOR",
        "TIME_PERIOD",
        "FREQ",
        "SEX",
        "AGE",
        "URBANISATION",
    ]

    df = (
        df
        .drop_duplicates(
            subset=unique_columns,
            keep="last",
        )
        .sort_values(
            [
                "REF_AREA",
                "INDICATOR",
                "TIME_PERIOD",
            ]
        )
        .reset_index(drop=True)
    )

    return df


# ============================================================
# Загрузка в PostgreSQL
# ============================================================

def load_dataframe_to_postgres(
    df: pd.DataFrame,
) -> int:
    """
    Загружает DataFrame в PostgreSQL.

    Если строка уже существует, обновляет значение
    и служебные атрибуты.
    """

    if df.empty:
        raise ValueError(
            "После преобразования DataFrame оказался пустым."
        )

    insert_sql = f"""
        INSERT INTO {TARGET_SCHEMA}.{TARGET_TABLE} (
            ref_area,
            indicator,
            time_period,
            obs_value,
            unit_measure,
            unit_mult,
            freq,
            sex,
            age,
            urbanisation
        )
        VALUES %s

        ON CONFLICT (
            ref_area,
            indicator,
            time_period,
            freq,
            sex,
            age,
            urbanisation
        )
        DO UPDATE SET
            obs_value = EXCLUDED.obs_value,
            unit_measure = EXCLUDED.unit_measure,
            unit_mult = EXCLUDED.unit_mult,
            loaded_at = CURRENT_TIMESTAMP;
    """

    # NaN нельзя напрямую корректно передавать в NUMERIC.
    # Превращаем его в None → SQL NULL.
    df_for_insert = df.where(
        pd.notna(df),
        None,
    )

    records = list(
        df_for_insert[
            [
                "REF_AREA",
                "INDICATOR",
                "TIME_PERIOD",
                "OBS_VALUE",
                "UNIT_MEASURE",
                "UNIT_MULT",
                "FREQ",
                "SEX",
                "AGE",
                "URBANISATION",
            ]
        ].itertuples(
            index=False,
            name=None,
        )
    )

    conn = get_postgres_connection()

    try:
        with conn.cursor() as cur:
            execute_values(
                cur=cur,
                sql=insert_sql,
                argslist=records,
                page_size=1000,
            )

        conn.commit()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()

    return len(records)


# ============================================================
# Общая ETL-задача
# ============================================================

def extract_transform_load():
    """
    Выполняет полный процесс:
    API → pandas → PostgreSQL.
    """

    df = fetch_data360_data()

    print(
        f"Получено из API: "
        f"{len(df)} строк."
    )

    df = transform_data(df)

    print(
        f"После преобразования: "
        f"{len(df)} строк."
    )

    print(
        "Страны:",
        sorted(df["REF_AREA"].unique().tolist()),
    )

    print(
        "Показатели:",
        sorted(df["INDICATOR"].unique().tolist()),
    )

    inserted_rows = load_dataframe_to_postgres(df)

    print(
        f"Загружено или обновлено: "
        f"{inserted_rows} строк."
    )


# ============================================================
# DAG
# ============================================================

default_args = {
    "owner": "nurislam",
    "depends_on_past": False,
    "retries": 3,
    "retry_delay": timedelta(minutes=5),
}


with DAG(
    dag_id="worldbank_data360_cis_indicators",
    description=(
        "Загрузка населения и ВВП стран СНГ "
        "из World Bank Data360"
    ),
    default_args=default_args,
    start_date=datetime(
        2026,
        7,
        1,
        tz="Asia/Almaty",
    ),
    schedule="@daily",
    catchup=False,
    max_active_runs=1,
    tags=[
        "worldbank",
        "data360",
        "cis",
        "etl",
    ],
) as dag:

    create_table = PythonOperator(
        task_id="create_table",
        python_callable=create_table_if_not_exists,
    )

    load_data = PythonOperator(
        task_id="extract_transform_load",
        python_callable=extract_transform_load,
    )

    create_table >> load_data