"""Поиск фильмов по жанру и удаление устаревших фильмов (IMDb Top 250).

Примеры запуска::

    .\\.venv\\Scripts\\python.exe main.py search_genre Drama
    .\\.venv\\Scripts\\python.exe main.py search_genre "Sci-Fi"
    .\\.venv\\Scripts\\python.exe main.py delete_before 2010

База должна быть предварительно заполнена: ``python import_imdb_250.py``.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from db import DatabaseManager

# Пути считаются от папки скрипта, а не от текущей рабочей папки.
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "database" / "VPc05.sqlite"

# Таблица, которую создаёт скрипт импорта CSV.
TABLE_NAME = "imdb_top_250"

# Жанры в базе хранятся строкой вида «Drama | Crime». Чтобы «Drama» не
# находила, например, «Melodrama», ищем точное название жанра: обрамляем
# список и искомое значение разделителями « | » и сравниваем целиком.
GENRE_CONDITION = (
    "instr(' | ' || lower(genre) || ' | ', ' | ' || lower(?) || ' | ') > 0"
)


@contextmanager
def _open_database() -> Iterator[DatabaseManager]:
    """Открыть базу с фильмами и проверить, что таблица существует.

    Возвращает:
        Iterator[DatabaseManager]: менеджер базы внутри блока ``with``.

    Исключения:
        RuntimeError: если файл базы отсутствует или в ней нет таблицы с
            фильмами (то есть не выполнен импорт CSV).
    """
    if not DB_PATH.is_file():
        raise RuntimeError(
            f"База данных не найдена: {DB_PATH}. "
            "Сначала выполните импорт: python import_imdb_250.py"
        )

    db = DatabaseManager(DB_PATH)
    with db:
        if not db.table_exists(TABLE_NAME):
            raise RuntimeError(
                f"Таблица {TABLE_NAME!r} не найдена. "
                "Сначала выполните импорт: python import_imdb_250.py"
            )
        yield db


def search_movie_by_genre(genre: str) -> list[dict[str, Any]]:
    """Найти фильмы по жанру.

    Параметры:
        genre (str): название жанра, например ``"Drama"`` или ``"Sci-Fi"``.
            Регистр значения не имеет, лишние пробелы удаляются.

    Возвращает:
        list[dict[str, Any]]: найденные фильмы с полями ``rank``, ``title``,
        ``year``, ``genre``, ``duration_minutes``, ``rating`` и ``imdb_url``.
        Список
        отсортирован по рейтингу IMDb (от высокого к низкому). Если ничего
        не найдено, возвращается пустой список.

    Исключения:
        ValueError: если жанр не указан или состоит только из пробелов.
        RuntimeError: если файл базы отсутствует или в ней нет таблицы с
            фильмами (то есть не выполнен импорт CSV).
    """
    genre = " ".join(genre.split())
    if not genre:
        raise ValueError("Жанр не может быть пустым.")

    with _open_database() as db:
        rows = db.select(
            TABLE_NAME,
            [
                "rank",
                "title",
                "year",
                "genre",
                "duration_minutes",
                "rating",
                "imdb_url",
            ],
            where=GENRE_CONDITION,
            params=(genre,),
            order_by="rating DESC, rank",
        )

    return DatabaseManager.rows_to_dicts(rows)


def delete_all_movies_older_than_year(year: int) -> int:
    """Удалить все фильмы, выпущенные раньше указанного года.

    Фильмы с неизвестным годом (``NULL``) не удаляются, так как их возраст
    невозможно определить.

    Параметры:
        year (int): граничный год; удаляются фильмы с годом **меньше** него.
            Например, при значении ``2010`` останутся фильмы 2010 года и
            новее.

    Возвращает:
        int: количество удалённых записей.

    Исключения:
        ValueError: если год не положительный.
        RuntimeError: если файл базы отсутствует или в ней нет таблицы с
            фильмами (то есть не выполнен импорт CSV).
    """
    if year <= 0:
        raise ValueError("Год должен быть положительным числом.")

    with _open_database() as db:
        deleted = db.delete(TABLE_NAME, where="year < ?", params=(year,))

    return deleted


def format_imdb_link(url: str | None, *, enabled: bool) -> str:
    """Подготовить ссылку на страницу фильма для вывода в терминал.

    Если ссылки включены, адрес оборачивается escape-последовательностью
    OSC 8 — такую ссылку можно открыть кликом в Windows Terminal, VS Code,
    iTerm2 и других современных терминалах. Если вывод перенаправляется в
    файл или ссылки отключены, печатается обычный текст URL.

    Параметры:
        url (str | None): адрес страницы фильма на IMDb.
        enabled (bool): оборачивать ли ссылку управляющей последовательностью.

    Возвращает:
        str: кликабельная ссылка, обычный URL или «—», если адреса нет.
    """
    if not url:
        return "—"
    if not enabled:
        return url
    return f"\x1b]8;;{url}\x1b\\{url}\x1b]8;;\x1b\\"


def print_movies(genre: str, movies: list[dict[str, Any]]) -> None:
    """Напечатать результаты поиска в виде таблицы с ссылками на IMDb.

    Параметры:
        genre (str): жанр, по которому выполнялся поиск.
        movies (list[dict[str, Any]]): найденные фильмы.
    """
    if not movies:
        print(f"Фильмы в жанре {genre!r} не найдены.")
        return

    # Ссылки делаем кликабельными только при интерактивном выводе, чтобы не
    # засорять файлы управляющими последовательностями. FORCE_HYPERLINK=1
    # позволяет включить их принудительно.
    links_enabled = (
        os.environ.get("FORCE_HYPERLINK") == "1"
        or sys.stdout.isatty() and os.environ.get("TERM") != "dumb"
    )

    print(f"Найдено фильмов в жанре {genre!r}: {len(movies)}\n")
    print(
        f"{'#':>3}  {'Фильм':<45} {'Год':>4}  {'Мин':>3}  "
        f"{'Рейтинг':<7}  Ссылка"
    )
    print("-" * 120)
    for movie in movies:
        title = movie["title"]
        if len(title) > 45:
            title = title[:42] + "..."
        year = movie["year"] if movie["year"] is not None else "—"
        minutes = (
            movie["duration_minutes"]
            if movie["duration_minutes"] is not None
            else "—"
        )
        rating = movie["rating"] if movie["rating"] is not None else "—"
        link = format_imdb_link(movie["imdb_url"], enabled=links_enabled)
        print(
            f"{movie['rank']:>3}  {title:<45} {year:>4}  {minutes:>3}  "
            f"{rating:<7}  {link}"
        )

    if links_enabled:
        print("\nСсылки на IMDb открываются кликом (в некоторых терминалах — Ctrl+клик).")


def build_parser() -> argparse.ArgumentParser:
    """Создать парсер командной строки с подкомандами.

    Возвращает:
        argparse.ArgumentParser: парсер команд ``search_genre`` и
        ``delete_before``.
    """
    parser = argparse.ArgumentParser(
        description="Работа с базой фильмов IMDb Top 250."
    )
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
        metavar="КОМАНДА",
        help="что выполнить",
    )

    search_parser = subparsers.add_parser(
        "search_genre",
        help="найти фильмы по жанру",
        description="Найти фильмы по жанру и показать ссылки на IMDb.",
    )
    search_parser.add_argument(
        "genre",
        help='жанр, например "Drama", "action" или "horror"',
    )

    delete_parser = subparsers.add_parser(
        "delete_before",
        help="удалить фильмы старше указанного года",
        description="Удалить все фильмы, выпущенные раньше указанного года.",
    )
    delete_parser.add_argument(
        "year",
        type=int,
        help="граничный год: удаляются фильмы с годом меньше указанного",
    )

    return parser


def main() -> int:
    """Точка входа: выполнить выбранную подкоманду.

    Возвращает:
        int: код завершения (0 — успех, 1 — ошибка ввода или отсутствие базы).
    """
    parser = build_parser()
    args = parser.parse_args()

    try:
        if args.command == "search_genre":
            movies = search_movie_by_genre(args.genre)
            print_movies(args.genre.strip(), movies)
        elif args.command == "delete_before":
            deleted = delete_all_movies_older_than_year(args.year)
            print(f"Удалено фильмов старше {args.year} года: {deleted}")
    except (ValueError, RuntimeError) as error:
        print(f"Ошибка: {error}")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
