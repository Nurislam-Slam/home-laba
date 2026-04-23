from airflow import DAG
from airflow.operators.python import PythonOperator
from datetime import datetime
import psycopg2, random, string, io, os

def create_table_if_not_exists():
    conn = psycopg2.connect(
        host='db',
        database=os.getenv('POSTGRES_DB', 'homelab'),
        user=os.getenv('POSTGRES_USER', 'ns'),
        password=os.getenv('POSTGRES_PASSWORD', 'ipn')
    )
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS public.stress_test (
            id SERIAL PRIMARY KEY,
            value BIGINT NOT NULL,
            random_hash VARCHAR(16) NOT NULL,
            created_at TIMESTAMP NOT NULL
        );
    """)
    conn.commit()
    cur.close()
    conn.close()

def insert_bulk_copy(batch_size: int = 50000):
    conn = psycopg2.connect(
        host='db',
        database=os.getenv('POSTGRES_DB', 'homelab'),
        user=os.getenv('POSTGRES_USER', 'ns'),
        password=os.getenv('POSTGRES_PASSWORD', 'ipn')
    )
    cur = conn.cursor()
    output = io.StringIO()
    for _ in range(batch_size):
        value = random.randint(0, 2**63 - 1)
        random_hash = ''.join(random.choices(string.ascii_letters + string.digits, k=16))
        created_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        output.write(f"{value}\t{random_hash}\t{created_at}\n")
    output.seek(0)
    records = [(random.randint(1, 2**63-1),
            ''.join(random.choices(string.ascii_letters+string.digits, k=16)),
            datetime.now()) for _ in range(50000)]
    cur.executemany("INSERT INTO public.stress_test (value, random_hash, created_at) VALUES (%s, %s, %s)", records)
    conn.commit()
    cur.close()
    conn.close()

with DAG(
    'pg_stress_write_highload',
    start_date=datetime(2026, 2, 19),
    schedule_interval='* * * * *',
    catchup=False,
    max_active_runs=20,
    concurrency=20,
    tags=['stress','write','highload']
) as dag:

    create_table = PythonOperator(
        task_id='create_table',
        python_callable=create_table_if_not_exists
    )

    insert_tasks = [
        PythonOperator(
            task_id=f'insert_bulk_copy_{i}',
            python_callable=insert_bulk_copy,
            op_kwargs={'batch_size': 100000}
        )
        for i in range(40)
    ]

    create_table >> insert_tasks  # зависимость: сначала таблица, потом вставка
