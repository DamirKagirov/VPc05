"""Импорт CSV-файла с рейтингом IMDb Top 250 в базу данных SQLite.

Скрипт читает CSV (по умолчанию ``.venv/data/imdb_top_250.csv``), приводит
данные к нужным типам и загружает их в таблицу ``imdb_top_250`` с помощью
модуля :mod:`db`. Повторный запуск безопасен: записи обновляются по номеру
рейтинга (``rank``), а устаревшие строки удаляются.

Запуск::

    .\\.venv\\Scripts\\python.exe import_imdb_250.py

    # другой CSV или другая база:
    .\\.venv\\Scripts\\python.exe import_imdb_250.py путь\\к\\файлу.csv --db database\\other.sqlite

Колонки CSV: пустая колонка с номером, Title, Year, Genre, Duration, Origin,
Director, IMDB rating, Rating count, IMDB link.
"""

from __future__ import annotations

import argparse
import csv
import logging
import re
import sys
from pathlib import Path
from typing import Any

from db import DatabaseManager

# Логирование операций с базой (SQL виден на уровне DEBUG).
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)

# Пути по умолчанию считаются от папки скрипта.
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CSV_PATH = BASE_DIR / ".venv" / "data" / "imdb_top_250.csv"
DEFAULT_DB_PATH = BASE_DIR / "database" / "VPc05.sqlite"

# Имя таблицы и её схема: типы подобраны под содержимое CSV.
TABLE_NAME = "imdb_top_250"
TABLE_COLUMNS = {
    "rank": "INTEGER PRIMARY KEY",          # номер в рейтинге (1–250)
    "title": "TEXT NOT NULL",
    "year": "INTEGER",
    "genre": "TEXT",
    "duration": "TEXT",                     # исходная строка, например «2h 22min»
    "duration_minutes": "INTEGER",          # длительность в минутах
    "origin": "TEXT",
    "director": "TEXT",
    "rating": "REAL",
    "rating_count": "INTEGER",
    "imdb_url": "TEXT",
}

# Разбор длительности вида «2h 22min» или «142 min».
_DURATION_RE = re.compile(r"^(?:(\d+)\s*h)?\s*(?:(\d+)\s*min)?$", re.IGNORECASE)


def clean(value: Any) -> str:
    """Очистить значение: убрать BOM/неразрывные пробелы и лишние пробелы.

    Параметры:
        value (Any): исходное значение из CSV.

    Возвращает:
        str: нормализованная строка (пустая, если значения нет).
    """
    if value is None:
        return ""
    text = str(value).replace("\xa0", " ")
    return " ".join(text.split())


def parse_duration(value: str) -> int | None:
    """Перевести длительность фильма в минуты.

    Параметры:
        value (str): строка вида ``"2h 22min"``, ``"1h"``, ``"45min"``.

    Возвращает:
        int | None: длительность в минутах или ``None``, если разобрать
        строку не удалось.
    """
    text = clean(value)
    if not text:
        return None

    match = _DURATION_RE.match(text)
    if not match:
        return None

    hours, minutes = match.groups()
    if hours is None and minutes is None:
        return None

    return int(hours or 0) * 60 + int(minutes or 0)


def parse_record(row: dict[str, str]) -> dict[str, Any] | None:
    """Преобразовать одну строку CSV в словарь для вставки в базу.

    Параметры:
        row (dict[str, str]): строка CSV с уже очищенными именами колонок.

    Возвращает:
        dict[str, Any] | None: данные фильма или ``None``, если строка пустая.

    Исключения:
        ValueError: если обязательные поля (номер или название) некорректны.
    """
    title = clean(row.get("Title"))
    rank_text = clean(row.get("") or row.get("Unnamed: 0"))

    if not title and not rank_text:
        return None
    if not title:
        raise ValueError("не заполнено название фильма")
    if not rank_text.isdigit():
        raise ValueError(f"некорректный номер в рейтинге: {rank_text!r}")

    year_text = clean(row.get("Year"))
    rating_text = clean(row.get("IMDB rating")).replace(",", ".")
    count_text = clean(row.get("Rating count")).replace(",", "")

    year = int(year_text) if year_text.isdigit() else None
    rating = float(rating_text) if rating_text else None
    rating_count = int(count_text) if count_text.isdigit() else None

    duration_raw = clean(row.get("Duration"))

    return {
        "rank": int(rank_text),
        "title": title,
        "year": year,
        "genre": clean(row.get("Genre")) or None,
        "duration": duration_raw or None,
        "duration_minutes": parse_duration(duration_raw),
        "origin": clean(row.get("Origin")) or None,
        "director": clean(row.get("Director")) or None,
        "rating": rating,
        "rating_count": rating_count,
        "imdb_url": clean(row.get("IMDB link")) or None,
    }


def read_csv(csv_path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Прочитать CSV-файл и вернуть подготовленные записи и список проблем.

    Параметры:
        csv_path (Path): путь к CSV-файлу (кодировка UTF-8, допускается BOM).

    Возвращает:
        tuple[list[dict[str, Any]], list[str]]: записи для загрузки и описания
        пропущенных/некорректных строк.

    Исключения:
        ValueError: если файл пуст или в нём нет заголовка.
    """
    records: list[dict[str, Any]] = []
    problems: list[str] = []

    with csv_path.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if not reader.fieldnames:
            raise ValueError("CSV-файл пуст или не содержит строки заголовка.")

        for line_number, raw_row in enumerate(reader, start=2):
            row = {
                clean(key): value
                for key, value in raw_row.items()
                if key is not None
            }
            try:
                record = parse_record(row)
            except (TypeError, ValueError) as error:
                problems.append(f"строка {line_number}: {error}")
                continue

            if record is None:
                problems.append(f"строка {line_number}: пустая строка, пропущена")
                continue

            records.append(record)

    return records, problems


def parse_args() -> argparse.Namespace:
    """Разобрать аргументы командной строки.

    Возвращает:
        argparse.Namespace: путь к CSV, путь к базе и имя таблицы.
    """
    parser = argparse.ArgumentParser(
        description="Загрузка IMDb Top 250 из CSV в базу данных SQLite."
    )
    parser.add_argument(
        "csv",
        nargs="?",
        default=str(DEFAULT_CSV_PATH),
        help=f"путь к CSV-файлу (по умолчанию {DEFAULT_CSV_PATH})",
    )
    parser.add_argument(
        "--db",
        default=str(DEFAULT_DB_PATH),
        help=f"путь к файлу базы данных (по умолчанию {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--table",
        default=TABLE_NAME,
        help=f"имя таблицы для импорта (по умолчанию {TABLE_NAME})",
    )
    return parser.parse_args()


def main() -> int:
    """Выполнить импорт CSV в базу данных.

    Возвращает:
        int: код завершения (0 — успех, 1 — ошибка входных данных).
    """
    args = parse_args()
    csv_path = Path(args.csv).expanduser().resolve()
    db_path = Path(args.db).expanduser().resolve()

    if not csv_path.is_file():
        print(f"Ошибка: CSV-файл не найден: {csv_path}", file=sys.stderr)
        return 1

    print(f"CSV-файл: {csv_path}")
    print(f"База данных: {db_path}")

    try:
        records, problems = read_csv(csv_path)
    except (OSError, UnicodeDecodeError, ValueError) as error:
        print(f"Ошибка чтения CSV: {error}", file=sys.stderr)
        return 1

    if not records:
        print("Ошибка: в CSV нет корректных записей для импорта.", file=sys.stderr)
        return 1

    if problems:
        print(f"Пропущено строк: {len(problems)}")
        for problem in problems[:10]:
            print(f"  - {problem}")

    with DatabaseManager(db_path) as db:
        db.create_table(args.table, TABLE_COLUMNS)
        db.create_index(f"idx_{args.table}_rating", args.table, ["rating"])
        db.create_index(f"idx_{args.table}_year", args.table, ["year"])

        # Загружаем всё одной транзакцией: при ошибке база останется прежней.
        with db.transaction():
            for record in records:
                db.upsert(
                    args.table,
                    record,
                    conflict_columns=["rank"],
                )

            # Удаляем записи, которых больше нет в CSV (если файл сократился).
            existing_ranks = {row["rank"] for row in db.select(args.table, ["rank"])}
            imported_ranks = {record["rank"] for record in records}
            stale_ranks = sorted(existing_ranks - imported_ranks)
            if stale_ranks:
                db.delete(args.table, where={"rank": stale_ranks})

        total = db.count(args.table)
        top = db.select(
            args.table,
            ["rank", "title", "year", "rating"],
            order_by="rating DESC, rank",
            limit=5,
        )

        print(f"\nИмпортировано записей: {len(records)}")
        if stale_ranks:
            print(f"Удалено устаревших записей: {len(stale_ranks)}")
        print(f"Всего строк в таблице {args.table!r}: {total}")
        print("\nТоп-5 по рейтингу IMDb:")
        for row in top:
            print(
                f"  {row['rank']:>3}. {row['title']} "
                f"({row['year']}) — {row['rating']}"
            )

    print("\nГотово. Подключение закрыто.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
