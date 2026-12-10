"""Pass the coursework snapshots through a local Apache Kafka demonstration topic."""
import argparse
import json
import os
import subprocess
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

snapshots = import_module('03_snapshots')


# запускаем штатный скрипт Kafka и получаем его вывод
# home -> путь к Kafka. name -> часть имени команды. data -> данные для отправителя
def tool(home, name, *args, data=None, timeout=90, check=True):
    return subprocess.run(
        [str(home / 'bin' / f'kafka-{name}.sh'), *args],
        input=data, capture_output=True, encoding='utf-8', check=check, timeout=timeout,
    )


# собираем настройки одного локального процесса Kafka с двумя ролями
# broker_port -> порт для отправителя и получателя. controller_port -> порт управления
def config_text(log_dir, broker_port, controller_port):
    settings = {
        'process.roles': 'broker,controller',
        'node.id': 1,
        'controller.quorum.bootstrap.servers': f'127.0.0.1:{controller_port}',
        'controller.listener.names': 'CONTROLLER',
        'listeners': f'PLAINTEXT://127.0.0.1:{broker_port},CONTROLLER://127.0.0.1:{controller_port}',
        'advertised.listeners': f'PLAINTEXT://127.0.0.1:{broker_port}',
        'inter.broker.listener.name': 'PLAINTEXT',
        'listener.security.protocol.map': 'CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT',
        'log.dirs': log_dir,
        'num.partitions': 3,
        'offsets.topic.replication.factor': 1,
        'transaction.state.log.replication.factor': 1,
        'transaction.state.log.min.isr': 1,
        'group.initial.rebalance.delay.ms': 0,
    }
    return ''.join(f'{key}={value}\n' for key, value in settings.items())


# ждём, пока брокер сможет ответить на запрос списка тем
# log_path -> журнал запуска, который поможет найти причину ошибки
def wait_for_broker(home, broker, address, log_path):
    deadline = monotonic() + 55
    while monotonic() < deadline:
        if broker.poll() is not None:
            raise RuntimeError(f'Kafka broker stopped. See {log_path}')
        try:
            ready = tool(
                home, 'topics', '--bootstrap-server', address, '--list', timeout=6, check=False,
            )
            if ready.returncode == 0:
                return
        except subprocess.TimeoutExpired:
            pass
        sleep(1)
    raise TimeoutError(f'Kafka broker did not become ready. See {log_path}')


# передаём снимки в новую тему и читаем их обратно для сверки
# rows -> записи до отправки. records -> записи после чтения из Kafka
def send_and_receive(home, address, rows):
    topic = f'sim-snapshots-{uuid4().hex[:8]}'
    tool(home, 'topics', '--bootstrap-server', address, '--create', '--topic', topic,
         '--partitions', '3', '--replication-factor', '1')
    # номер зоны до разделителя служит ключом, JSON после него содержит весь снимок
    batch = ''.join(f'{row[1]}|{json.dumps(dict(zip(snapshots.FIELDS, row)), separators=(",", ":"))}\n'
                    for row in rows)
    tool(home, 'console-producer', '--bootstrap-server', address, '--topic', topic,
         '--property', 'parse.key=true', '--property', 'key.separator=|',
         '--producer-property', 'acks=all', data=batch)
    received = tool(
        home, 'console-consumer', '--bootstrap-server', address, '--topic', topic,
        '--from-beginning', '--max-messages', str(len(rows)), '--timeout-ms', '45000',
    ).stdout
    decoded = [json.loads(line) for line in received.splitlines() if line.strip()]
    records = sorted((tuple(record[field] for field in snapshots.FIELDS) for record in decoded),
                     key=lambda row: (row[0], row[1]))
    if records != rows:
        raise RuntimeError('Kafka round trip did not preserve the original snapshots')
    return topic, records


# запускаем брокер, прогоняем снимки через Kafka и пишем CSV и отчёт
# --output -> папка, из которой Spark затем возьмёт snapshots.csv
def run():
    parser = argparse.ArgumentParser(description='Validate a local Kafka round trip for the SIM project.')
    parser.add_argument('--kafka-home', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--broker-port', type=int, default=19092)
    parser.add_argument('--controller-port', type=int, default=19093)
    args = parser.parse_args()
    if args.broker_port == args.controller_port or any(
        not 1024 <= port <= 65535 for port in (args.broker_port, args.controller_port)
    ):
        parser.error('Choose two different TCP ports between 1024 and 65535.')
    home = args.kafka_home.resolve(strict=True)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    log_path = output / 'broker.log'
    address = f'127.0.0.1:{args.broker_port}'
    rows = list(snapshots.original_snapshots())
    with TemporaryDirectory(prefix='sim-kafka-') as scratch:
        root = Path(scratch)
        settings = root / 'server.properties'
        settings.write_text(config_text(root / 'logs', args.broker_port, args.controller_port), encoding='utf-8')
        cluster = tool(home, 'storage', 'random-uuid').stdout.strip()
        tool(home, 'storage', 'format', '--standalone', '-t', cluster, '-c', str(settings))
        with log_path.open('w', encoding='utf-8') as log:
            broker = subprocess.Popen(
                [str(home / 'bin' / 'kafka-server-start.sh'), str(settings)],
                stdout=log, stderr=subprocess.STDOUT,
                env={**os.environ, 'KAFKA_HEAP_OPTS': '-Xms256m -Xmx768m'},
            )
            try:
                wait_for_broker(home, broker, address, log_path)
                topic, received = send_and_receive(home, address, rows)
                snapshots.write_snapshots(output / 'snapshots.csv', received)
                report = {
                    'topic': topic, 'partitions': 3, 'sent': len(rows), 'received': len(received),
                    'missing_snapshots': sum(row[4] is None for row in received),
                    'matches_original_snapshots': True,
                }
                (output / 'kafka-report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
                print(json.dumps(report), flush=True)
            finally:
                broker.terminate()
                try:
                    broker.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    broker.kill()
                    broker.wait()


if __name__ == '__main__':
    try:
        run()
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.stderr.strip() or str(error)) from error
