from airflow import DAG
from airflow.operators.python import PythonOperator
from datetime import datetime
import psycopg2
import random
import os

def stress_read(batch_size: int = 10000, max_id: int = 1000000):
    """
    Делает случайные SELECT запросы к таблице stress_test
    batch_size - сколько строк считывать за один раз
    max_id - максимальный id в таблице
    """
    conn = psycopg2.connect(
        host="db",
        database=os.getenv("POSTGRES_DB", "homelab"),
        user=os.getenv("POSTGRES_USER", "ns"),
        password=os.getenv("POSTGRES_PASSWORD", "ipn"),
        port=5432
    )
    cur = conn.cursor()
    
    for _ in range(batch_size // 1000):  # делаем много запросов подряд
        start_id = random.randint(1, max_id - 1000)
        end_id = start_id + 999
        cur.execute(
            "SELECT * FROM public.stress_test WHERE id BETWEEN %s AND %s ORDER BY random() LIMIT 1000;",
            (start_id, end_id)
        )
        _ = cur.fetchall()  # просто читаем данные, не обрабатываем

    cur.close()
    conn.close()

with DAG(
    'pg_stress_read_highload',
    start_date=datetime(2026, 2, 18),
    schedule_interval='* * * * *',  # запуск каждую минуту
    catchup=False,
    max_active_runs=300,  # до 10 параллельных DAG run
    concurrency=300,      # до 10 тасков параллельно
    tags=['stress','read','highload']
) as dag:

    tasks = []
    # создаём 10 параллельных тасков
    for i in range(300):
        task = PythonOperator(
            task_id=f'stress_read_{i}',
            python_callable=stress_read,
            op_kwargs={
                'batch_size': 10000,  # сколько строк всего за этот таск
                'max_id': 5000000      # поставь актуальный max id из твоей таблицы
            }
        )
        tasks.append(task)
