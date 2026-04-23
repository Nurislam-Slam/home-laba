from airflow import DAG
from airflow.operators.python import PythonOperator
from datetime import datetime, timedelta
import psycopg2
import random
import os

default_args = {
    'owner': 'airflow',
    'depends_on_past': False,
    'retries': 1,
    'retry_delay': timedelta(seconds=10),
}

dag = DAG(
    'pg_insert_test',
    default_args=default_args,
    description='Простой DAG для вставки данных в PostgreSQL',
    schedule_interval='* * * * *',  # каждая минута
    start_date=datetime(2026, 2, 18),
    catchup=False,
    tags=['test', 'postgres']
)

def insert_data_to_pg():
    conn = psycopg2.connect(
    host='db',
    database=os.getenv('POSTGRES_DB', 'homelab'),
    user=os.getenv('POSTGRES_USER', 'ns'),
    password=os.getenv('POSTGRES_PASSWORD', 'ipn'),
    port=5432
)
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS public.test_data (
            id SERIAL PRIMARY KEY,
            value INT,
            created_at TIMESTAMP DEFAULT NOW()
        )
    """)

    random_value = random.randint(1, 100)
    cur.execute("INSERT INTO public.test_data (value) VALUES (%s)", (random_value,))
    conn.commit()
    cur.close()
    conn.close()
    print(f"Inserted value: {random_value}")

insert_task = PythonOperator(
    task_id='insert_random_data',
    python_callable=insert_data_to_pg,
    dag=dag
)
