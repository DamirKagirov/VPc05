"""Меню и командная строка для работы с базой IMDb Top 250.

Без аргументов открывается интерактивное меню::

    .\\.venv\\Scripts\\python.exe main.py

Команды можно вызывать и напрямую::

    .\\.venv\\Scripts\\python.exe main.py search_genre Drama
    .\\.venv\\Scripts\\python.exe main.py search_title god
    .\\.venv\\Scripts\\python.exe main.py top_after 2010
    .\\.venv\\Scripts\\python.exe main.py delete_before 2010
    .\\.venv\\Scripts\\python.exe main.py add

База должна быть предварительно заполнена: ``python import_imdb_250.py``.
"""

from __future__ import annotations

import argparse
import os
import sys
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

# Колонки, которые выводятся и возвращаются результатами поиска.
MOVIE_COLUMNS = [
    "rank",
    "title",
    "year",
    "genre",
    "duration_minutes",
    "rating",
    "imdb_url",
]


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

        rows = db.select(
            TABLE_NAME,
            MOVIE_COLUMNS,
            where=GENRE_CONDITION,
            params=(genre,),
            order_by="rating DESC, rank",
        )

    return DatabaseManager.rows_to_dicts(rows)


def search_movie_by_title(keyword: str) -> list[dict[str, Any]]:
    """Найти фильмы, в названии которых встречается слово или фраза.

    Поиск не зависит от регистра и ищет подстроку: слово ``"god"`` найдёт
    «The Godfather». Символы ``%`` и ``_`` воспринимаются как обычный текст.

    Параметры:
        keyword (str): слово или фраза из названия фильма. Лишние пробелы
            удаляются.

    Возвращает:
        list[dict[str, Any]]: найденные фильмы с полями :data:`MOVIE_COLUMNS`,
        отсортированные по рейтингу IMDb (от высокого к низкому). Если ничего
        не найдено, возвращается пустой список.

    Исключения:
        ValueError: если слово не указано или состоит только из пробелов.
        RuntimeError: если файл базы отсутствует или в ней нет таблицы с
            фильмами (то есть не выполнен импорт CSV).
    """
    keyword = " ".join(keyword.split())
    if not keyword:
        raise ValueError("Слово для поиска не может быть пустым.")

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

        rows = db.select(
            TABLE_NAME,
            MOVIE_COLUMNS,
            where="instr(lower(title), lower(?)) > 0",
            params=(keyword,),
            order_by="rating DESC, rank",
        )

    return DatabaseManager.rows_to_dicts(rows)


def top_movies_after_year(year: int, limit: int = 10) -> list[dict[str, Any]]:
    """Вернуть лучшие фильмы, выпущенные после указанного года.

    Фильмы с годом строго больше ``year`` сортируются по рейтингу IMDb (по
    убыванию), при равном рейтинге — по номеру в рейтинге. Фильмы с
    неизвестным годом (``NULL``) не участвуют.

    Параметры:
        year (int): граничный год; включаются фильмы с годом **больше** него.
            Например, при значении ``2010`` в выборку попадут фильмы 2011
            года и новее.
        limit (int): сколько фильмов вернуть (по умолчанию 10).

    Возвращает:
        list[dict[str, Any]]: не более ``limit`` фильмов с полями
        :data:`MOVIE_COLUMNS`, отсортированных по рейтингу.

    Исключения:
        ValueError: если год или количество фильмов не положительные.
        RuntimeError: если файл базы отсутствует или в ней нет таблицы с
            фильмами (то есть не выполнен импорт CSV).
    """
    if year <= 0:
        raise ValueError("Год должен быть положительным числом.")
    if limit <= 0:
        raise ValueError("Количество фильмов должно быть положительным.")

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

        rows = db.select(
            TABLE_NAME,
            MOVIE_COLUMNS,
            where="year > ?",
            params=(year,),
            order_by="rating DESC, rank",
            limit=limit,
        )

    return DatabaseManager.rows_to_dicts(rows)


def delete_all_movies_older_than_year(year: int) -> int:
    """Удалить все фильмы, выпущенные раньше указанного года.

    После непустого удаления автоматически выполняется ``VACUUM``: файл базы
    пересобирается, а освободившееся место возвращается операционной системе.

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

        deleted = db.delete(TABLE_NAME, where="year < ?", params=(year,))

        if deleted:
            # Удаление уже зафиксировано, поэтому VACUUM можно запускать:
            # он пересоберёт файл и вернёт освободившееся место на диске.
            db.vacuum()

    return deleted


def _ask_text(prompt: str, default: str | None = None) -> str:
    """Запросить у пользователя строку через ``input``.

    Параметры:
        prompt (str): текст приглашения.
        default (str | None): значение по умолчанию, которое подсказывается
            в квадратных скобках и используется при пустом вводе.

    Возвращает:
        str: введённая строка (без пробелов по краям) или значение по
        умолчанию.
    """
    hint = f" [{default}]" if default not in (None, "") else ""
    value = input(f"{prompt}{hint}: ").strip()
    return value or (default or "")


def _ask_int(
    prompt: str,
    *,
    default: int | None = None,
    required: bool = False,
    minimum: int | None = None,
) -> int | None:
    """Запросить целое число, повторяя вопрос при ошибке ввода.

    Параметры:
        prompt (str): текст приглашения.
        default (int | None): значение по умолчанию.
        required (bool): запрещать пустой ввод.
        minimum (int | None): минимально допустимое значение.

    Возвращает:
        int | None: введённое число или ``None`` для необязательного поля.
    """
    while True:
        text = _ask_text(prompt, str(default) if default is not None else None)

        if not text:
            if required:
                print("  Поле обязательно для заполнения.")
                continue
            return None

        try:
            value = int(text)
        except ValueError:
            print("  Нужно целое число, например 2010.")
            continue

        if minimum is not None and value < minimum:
            print(f"  Значение должно быть не меньше {minimum}.")
            continue

        return value


def _ask_float(
    prompt: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float | None:
    """Запросить дробное число (точка или запятая), повторяя вопрос при ошибке.

    Параметры:
        prompt (str): текст приглашения.
        minimum (float | None): минимально допустимое значение.
        maximum (float | None): максимально допустимое значение.

    Возвращает:
        float | None: введённое число или ``None`` для необязательного поля.
    """
    while True:
        text = _ask_text(prompt)
        if not text:
            return None

        try:
            value = float(text.replace(",", "."))
        except ValueError:
            print("  Нужно число, например 8.5 или 8,5.")
            continue

        if minimum is not None and value < minimum:
            print(f"  Значение должно быть не меньше {minimum}.")
            continue
        if maximum is not None and value > maximum:
            print(f"  Значение должно быть не больше {maximum}.")
            continue

        return value


def add_record() -> int:
    """Добавить фильм в базу через интерактивный опрос (``input``).

    Пользователю последовательно предлагается ввести номер в рейтинге,
    название, год, жанры, длительность, страну, режиссёра, рейтинг IMDb,
    число оценок и ссылку. Необязательные поля можно пропустить, нажав
    Enter. Номер по умолчанию — следующий за максимальным в базе.

    Возвращает:
        int: номер добавленного фильма в рейтинге (``rank``).

    Исключения:
        RuntimeError: если файл базы отсутствует или в ней нет таблицы с
            фильмами (то есть не выполнен импорт CSV).
    """
    print("Добавление фильма. Необязательные поля можно пропустить (Enter).")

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

        max_rank = int(
            db.fetch_value(f"SELECT COALESCE(MAX(rank), 0) FROM {TABLE_NAME}")
        )

        while True:
            rank = _ask_int(
                "Номер в рейтинге",
                default=max_rank + 1,
                required=True,
                minimum=1,
            )
            assert rank is not None  # required=True гарантирует значение

            if db.exists(TABLE_NAME, where={"rank": rank}):
                print(f"  Номер {rank} уже занят, укажите другой.")
                continue
            break

        while True:
            title = _ask_text("Название фильма")
            if title:
                break
            print("  Название обязательно для заполнения.")

        year = _ask_int("Год выпуска", minimum=1)
        genre = _ask_text("Жанры через ' | ' (например, Drama | Crime)")
        duration_minutes = _ask_int("Длительность в минутах", minimum=1)
        origin = _ask_text("Страна производства")
        director = _ask_text("Режиссёр")
        rating = _ask_float("Рейтинг IMDb", minimum=0, maximum=10)
        rating_count = _ask_int("Число оценок", minimum=0)
        imdb_url = _ask_text("Ссылка на IMDb")

        duration = None
        if duration_minutes is not None:
            hours, minutes = divmod(duration_minutes, 60)
            duration = f"{hours}h {minutes}min" if hours else f"{minutes}min"

        record = {
            "rank": rank,
            "title": title,
            "year": year,
            "genre": genre or None,
            "duration": duration,
            "duration_minutes": duration_minutes,
            "origin": origin or None,
            "director": director or None,
            "rating": rating,
            "rating_count": rating_count,
            "imdb_url": imdb_url or None,
        }

        db.insert(TABLE_NAME, record)

    return rank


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


def print_movies(caption: str, movies: list[dict[str, Any]]) -> None:
    """Напечатать результаты поиска в виде таблицы с ссылками на IMDb.

    Параметры:
        caption (str): описание поиска, например ``"в жанре 'Drama'"`` или
            ``"со словом 'god' в названии"``.
        movies (list[dict[str, Any]]): найденные фильмы.
    """
    if not movies:
        print(f"Фильмы {caption} не найдены.")
        return

    # Ссылки делаем кликабельными только при интерактивном выводе, чтобы не
    # засорять файлы управляющими последовательностями. FORCE_HYPERLINK=1
    # позволяет включить их принудительно.
    links_enabled = (
        os.environ.get("FORCE_HYPERLINK") == "1"
        or sys.stdout.isatty() and os.environ.get("TERM") != "dumb"
    )

    print(f"Найдено фильмов {caption}: {len(movies)}\n")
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


MENU_TEXT = """1. Поиск по жанру
2. Удаление старых фильмов
3. Добавление фильма
4. Поиск фильма по слову в названии
5. Топ-10 фильмов после указанного года по рейтингу
0. Выход"""


def run_menu() -> int:
    """Показать интерактивное меню и выполнять выбранные действия.

    Меню повторяется после каждой операции, пока пользователь не выберет
    пункт «0. Выход». Аргументы для действий запрашиваются через ``input``.

    Возвращает:
        int: код завершения (0 — обычный выход).
    """
    while True:
        print("\n" + "=" * 32)
        print(" IMDb Top 250")
        print("=" * 32)
        print(MENU_TEXT)

        try:
            choice = input("\nВыберите пункт меню: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nВыход.")
            return 0

        if not choice:
            continue
        if choice == "0":
            print("Выход.")
            return 0

        try:
            if choice == "1":
                genre = input("Введите жанр: ").strip()
                movies = search_movie_by_genre(genre)
                print_movies(f"в жанре {genre!r}", movies)
            elif choice == "2":
                year = _ask_int(
                    "Удалить фильмы старше года",
                    required=True,
                    minimum=1,
                )
                assert year is not None  # required=True гарантирует значение
                deleted = delete_all_movies_older_than_year(year)
                print(f"Удалено фильмов старше {year} года: {deleted}")
            elif choice == "3":
                rank = add_record()
                print(f"Фильм добавлен в базу, номер в рейтинге: {rank}")
            elif choice == "4":
                keyword = input("Введите слово из названия: ").strip()
                movies = search_movie_by_title(keyword)
                print_movies(f"со словом {keyword!r} в названии", movies)
            elif choice == "5":
                year = _ask_int(
                    "Показать топ-10 после года",
                    required=True,
                    minimum=1,
                )
                assert year is not None  # required=True гарантирует значение
                movies = top_movies_after_year(year)
                print_movies(f"в топ-10 после {year} года", movies)
            else:
                print("Нет такого пункта. Введите число от 0 до 5.")
        except (ValueError, RuntimeError) as error:
            print(f"Ошибка: {error}")
        except EOFError:
            print("\nВходные данные закончились.")
            return 0
        except KeyboardInterrupt:
            print("\nДействие отменено.")


def build_parser() -> argparse.ArgumentParser:
    """Создать парсер командной строки с подкомандами.

    Возвращает:
        argparse.ArgumentParser: парсер команд ``search_genre``,
        ``search_title``, ``top_after``, ``delete_before`` и ``add``.
    """
    parser = argparse.ArgumentParser(
        description="Работа с базой фильмов IMDb Top 250. "
        "Без команды открывается интерактивное меню."
    )
    subparsers = parser.add_subparsers(
        dest="command",
        required=False,
        metavar="КОМАНДА",
        help="что выполнить (без команды открывается меню)",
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

    title_parser = subparsers.add_parser(
        "search_title",
        help="найти фильмы по слову в названии",
        description="Найти фильмы, в названии которых есть указанное слово.",
    )
    title_parser.add_argument(
        "keyword",
        help='слово или фраза из названия, например "god"',
    )

    top_parser = subparsers.add_parser(
        "top_after",
        help="топ-10 фильмов после указанного года по рейтингу",
        description="Показать 10 фильмов, выпущенных после указанного года, "
        "с самым высоким рейтингом IMDb.",
    )
    top_parser.add_argument(
        "year",
        type=int,
        help="граничный год: включаются фильмы с годом больше указанного",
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

    subparsers.add_parser(
        "add",
        help="добавить фильм в базу",
        description="Интерактивно добавить новый фильм в базу.",
    )

    return parser


def main() -> int:
    """Точка входа: выполнить выбранную подкоманду.

    Возвращает:
        int: код завершения (0 — успех, 1 — ошибка ввода или отсутствие базы).
    """
    parser = build_parser()
    args = parser.parse_args()

    if args.command is None:
        return run_menu()

    try:
        if args.command == "search_genre":
            movies = search_movie_by_genre(args.genre)
            print_movies(f"в жанре {args.genre.strip()!r}", movies)
        elif args.command == "search_title":
            movies = search_movie_by_title(args.keyword)
            print_movies(f"со словом {args.keyword.strip()!r} в названии", movies)
        elif args.command == "top_after":
            movies = top_movies_after_year(args.year)
            print_movies(f"в топ-10 после {args.year} года", movies)
        elif args.command == "delete_before":
            deleted = delete_all_movies_older_than_year(args.year)
            print(f"Удалено фильмов старше {args.year} года: {deleted}")
        elif args.command == "add":
            rank = add_record()
            print(f"Фильм добавлен в базу, номер в рейтинге: {rank}")
    except (ValueError, RuntimeError) as error:
        print(f"Ошибка: {error}")
        return 1
    except KeyboardInterrupt:
        print("\nВвод отменён.")
        return 130

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
