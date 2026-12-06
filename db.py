"""Модуль для работы с базой данных SQLite3.

Содержит класс :class:`DatabaseManager` — удобную обёртку над стандартным модулем
``sqlite3``. Класс умеет подключаться к базе и отключаться от неё, выполнять
произвольный SQL, а также предоставляет готовые методы для типовых операций:
чтения, вставки, обновления, удаления, проверки существования записей и
обслуживания базы.

Особенности:

* поддержка контекстных менеджеров — как для самого подключения
  (``with DatabaseManager(...) as db:``), так и для транзакций
  (``with db.transaction():``), включая вложенные транзакции через SAVEPOINT;
* защита от SQL-инъекций в именах таблиц и колонок — все идентификаторы
  экранируются, а значения всегда передаются через параметры-заглушки ``?``;
* даты и время (``datetime.date`` / ``datetime.datetime``) автоматически
  сохраняются в виде строки ISO 8601;
* подробное логирование: каждый публичный метод пишет в лог факт вызова,
  время выполнения и ошибки (см. ниже).

Логирование
-----------

Модуль использует стандартный логгер с именем ``db``. По умолчанию он ничего
не выводит (подключён :class:`logging.NullHandler`), чтобы не засорять вывод
приложения. Чтобы увидеть логи, настройте ``logging`` в точке входа::

    import logging

    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )

Уровни сообщений:

* ``DEBUG`` — вход и выход из методов, параметры вызовов, тексты SQL,
  количество найденных/изменённых строк;
* ``INFO`` — подключение/отключение, изменение схемы, резервное копирование,
  обслуживание базы;
* ``WARNING`` — медленные вызовы (дольше 500 мс) и проблемы целостности;
* ``ERROR`` — исключения с полной трассировкой.

Пример использования::

    from db import DatabaseManager

    with DatabaseManager() as db:
        db.create_table(
            "users",
            {"id": "INTEGER PRIMARY KEY AUTOINCREMENT", "name": "TEXT NOT NULL"},
        )
        user_id = db.insert("users", {"name": "Иван"})
        db.update("users", {"name": "Пётр"}, where={"id": user_id})

        with db.transaction():
            db.insert("users", {"name": "Анна"})
            db.insert("users", {"name": "Ольга"})

        for row in db.select("users", order_by="id DESC"):
            print(dict(row))
"""

from __future__ import annotations

import functools
import logging
import re
import sqlite3
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

__all__ = ["DatabaseManager", "DEFAULT_DB_PATH", "logger"]

# Логгер модуля. Вывод появится только после настройки logging в приложении;
# NullHandler защищает от предупреждения «No handlers could be found».
logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

# Вызов дольше этого порога (в миллисекундах) считается медленным.
_SLOW_CALL_MS = 500.0

# Путь к базе по умолчанию: <папка проекта>/database/VPc05.sqlite
DEFAULT_DB_PATH = Path(__file__).resolve().parent / "database" / "VPc05.sqlite"

# Адаптеры типов: sqlite3 не умеет сохранять объекты date/datetime напрямую
# (начиная с Python 3.12 встроенные адаптеры объявлены устаревшими).
sqlite3.register_adapter(datetime, lambda value: value.isoformat(sep=" "))
sqlite3.register_adapter(date, lambda value: value.isoformat())

# Допустимые имена таблиц и колонок: латиница, цифры и подчёркивание.
# Точка разрешает обращение вида ``schema.table``.
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Разрешённые режимы журнала SQLite.
_JOURNAL_MODES = {"delete", "truncate", "persist", "memory", "wal", "off"}

# Тип параметров, которые можно передать в SQL-запрос.
Params = Sequence[Any] | Mapping[str, Any]


def _brief(value: Any, limit: int = 300) -> str:
    """Вернуть короткое однострочное представление значения для логов.

    Большие словари, списки и SQL-скрипты обрезаются, чтобы не раздувать
    файл журнала.

    Параметры:
        value (Any): значение, которое нужно показать в логе.
        limit (int): максимальная длина результата в символах.

    Возвращает:
        str: сокращённое представление значения.
    """
    text = value if isinstance(value, str) else repr(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _logged(method: Callable[..., Any]) -> Callable[..., Any]:
    """Декоратор, который логирует вызов, длительность и ошибки метода.

    На уровне ``DEBUG`` записываются имя метода, аргументы и время работы.
    Любое исключение пишется на уровне ``ERROR`` с трассировкой и
    пробрасывается дальше. Слишком долгие вызовы отмечаются как ``WARNING``.

    Параметры:
        method (Callable[..., Any]): декорируемый метод класса.

    Возвращает:
        Callable[..., Any]: обёртка с логированием.
    """

    @functools.wraps(method)
    def wrapper(self: "DatabaseManager", *args: Any, **kwargs: Any) -> Any:
        name = f"{type(self).__name__}.{method.__name__}"
        debug_enabled = logger.isEnabledFor(logging.DEBUG)

        if debug_enabled:
            details = [repr(arg) for arg in args]
            details.extend(f"{key}={value!r}" for key, value in kwargs.items())
            logger.debug(
                "%s() вызван: %s",
                name,
                _brief(", ".join(details)) if details else "без аргументов",
            )

        started = time.perf_counter()
        try:
            result = method(self, *args, **kwargs)
        except Exception:
            logger.exception("%s(): ошибка", name)
            raise

        elapsed_ms = (time.perf_counter() - started) * 1000

        if debug_enabled:
            logger.debug("%s(): завершён за %.1f мс", name, elapsed_ms)
        if elapsed_ms > _SLOW_CALL_MS:
            logger.warning(
                "%s(): медленный вызов — %.0f мс (порог %.0f мс)",
                name,
                elapsed_ms,
                _SLOW_CALL_MS,
            )

        return result

    return wrapper


class DatabaseManager:
    """Обёртка над подключением к базе данных SQLite3.

    Класс хранит одно активное подключение и предоставляет набор методов для
    работы с ним. Подключение можно открыть явно (:meth:`connect`) либо
    автоматически через контекстный менеджер::

        with DatabaseManager("database/VPc05.sqlite") as db:
            db.insert("users", {"name": "Иван"})

    Параметры:
        db_path (str | Path): путь к файлу базы данных. Если файла нет, он
            будет создан; родительские папки создаются автоматически.
        timeout (float): время (в секундах) ожидания снятия блокировки базы
            другим подключением.
        journal_mode (str): режим журнала SQLite (``WAL`` по умолчанию). Для
            однопользовательских сценариев можно использовать ``DELETE``.
        foreign_keys (bool): включать ли проверку внешних ключей.
        check_same_thread (bool): разрешать ли использование подключения из
            других потоков. По умолчанию ``True`` — подключение привязано к
            потоку, в котором было создано.

    Исключения:
        ValueError: если передан неизвестный режим журнала.
    """

    @_logged
    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        *,
        timeout: float = 30.0,
        journal_mode: str = "WAL",
        foreign_keys: bool = True,
        check_same_thread: bool = True,
    ) -> None:
        mode = journal_mode.lower()
        if mode not in _JOURNAL_MODES:
            logger.error("Неизвестный режим журнала: %r", journal_mode)
            raise ValueError(
                f"Неизвестный режим журнала {journal_mode!r}. "
                f"Допустимые значения: {', '.join(sorted(_JOURNAL_MODES))}."
            )

        self.path = Path(db_path).expanduser().resolve()
        self.timeout = timeout
        self.journal_mode = mode
        self.foreign_keys = foreign_keys
        self.check_same_thread = check_same_thread

        self._conn: sqlite3.Connection | None = None
        self._tx_depth = 0

        logger.info(
            "Создан DatabaseManager: файл=%s, журнал=%s, таймаут=%.1f c, "
            "внешние ключи=%s",
            self.path,
            self.journal_mode,
            self.timeout,
            "вкл" if self.foreign_keys else "выкл",
        )

    # ------------------------------------------------------------------
    # Служебные методы
    # ------------------------------------------------------------------

    def __repr__(self) -> str:
        """Вернуть строковое представление объекта для отладки."""
        state = "подключено" if self._conn is not None else "не подключено"
        return f"<{type(self).__name__} path={self.path!s} ({state})>"

    def __enter__(self) -> "DatabaseManager":
        """Открыть подключение при входе в блок ``with`` и вернуть себя."""
        logger.debug("Вход в контекст DatabaseManager (%s)", self.path)
        self.connect()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        """Закрыть подключение при выходе из блока ``with``.

        Если выход произошёл из-за исключения, незавершённая транзакция
        откатывается. Исключение не подавляется.
        """
        logger.debug(
            "Выход из контекста DatabaseManager (%s), исключение=%s",
            self.path,
            exc_type.__name__ if exc_type is not None else "нет",
        )
        if exc_type is not None and self._conn is not None and self._tx_depth:
            logger.debug("Откат незавершённой транзакции при выходе из контекста")
            try:
                self._conn.rollback()
            finally:
                self._tx_depth = 0
        self.close()
        return False

    @staticmethod
    def _quote_identifier(name: str) -> str:
        """Экранировать имя таблицы или колонки и проверить его безопасность.

        Имя оборачивается в двойные кавычки, а его части проверяются по
        шаблону допустимых символов. Это не даёт использовать имена как
        средство для SQL-инъекции.

        Параметры:
            name (str): имя объекта, при необходимости с точкой
                (``schema.table``).

        Возвращает:
            str: безопасное для подстановки в SQL имя, например ``"users"``.

        Исключения:
            TypeError: если имя не является строкой.
            ValueError: если имя содержит недопустимые символы.
        """
        if not isinstance(name, str):
            raise TypeError(f"Имя должно быть строкой, получено {type(name).__name__}.")
        if not name:
            raise ValueError("Имя таблицы или колонки не может быть пустым.")

        parts = name.split(".")
        for part in parts:
            if not _IDENTIFIER_RE.match(part):
                logger.error("Недопустимое имя таблицы или колонки: %r", name)
                raise ValueError(
                    f"Недопустимое имя {name!r}: разрешены только латиница, "
                    "цифры и подчёркивание."
                )
        return ".".join(f'"{part}"' for part in parts)

    @staticmethod
    def _quote_columns(columns: str | Iterable[str]) -> str:
        """Преобразовать список колонок в безопасный SQL-фрагмент.

        Параметры:
            columns (str | Iterable[str]): строка ``"*"``, одна колонка,
                список колонок или строка с колонками через запятую.

        Возвращает:
            str: фрагмент вида ``"id", "name"`` или ``*``.
        """
        if isinstance(columns, str):
            text = columns.strip()
            if text == "*":
                return "*"
            items = [part.strip() for part in text.split(",") if part.strip()]
        else:
            items = list(columns)

        if not items:
            logger.error("Попытка выбрать данные с пустым списком колонок")
            raise ValueError("Список колонок не может быть пустым.")

        return ", ".join(DatabaseManager._quote_identifier(item) for item in items)

    def _quote_order_by(self, order_by: str) -> str:
        """Проверить и экранировать выражение сортировки ``ORDER BY``.

        Параметры:
            order_by (str): строка вида ``"name DESC, id"``.

        Возвращает:
            str: безопасный SQL-фрагмент сортировки.

        Исключения:
            ValueError: если выражение содержит посторонние символы.
        """
        terms: list[str] = []
        for raw_term in order_by.split(","):
            tokens = raw_term.split()
            if not tokens or len(tokens) > 2:
                logger.error("Некорректное выражение сортировки: %r", raw_term)
                raise ValueError(f"Некорректное выражение сортировки: {raw_term!r}.")

            term = self._quote_identifier(tokens[0])
            if len(tokens) == 2:
                direction = tokens[1].upper()
                if direction not in ("ASC", "DESC"):
                    logger.error("Недопустимое направление сортировки: %r", tokens[1])
                    raise ValueError(
                        f"Направление сортировки должно быть ASC или DESC, "
                        f"получено {tokens[1]!r}."
                    )
                term += f" {direction}"
            terms.append(term)

        return ", ".join(terms)

    def _build_where(
        self,
        where: Mapping[str, Any] | str | None,
        params: Params,
    ) -> tuple[str, Params]:
        """Собрать SQL-фрагмент ``WHERE`` и параметры к нему.

        Поддерживаются два варианта условия:

        * строка с заглушками — ``"age > ? AND name = ?"`` (параметры
          передаются в ``params``);
        * словарь — ``{"age": 30, "name": "Иван"}`` (равенство колонок,
          ``None`` превращается в ``IS NULL``, а список значений — в ``IN``).

        Параметры:
            where (Mapping[str, Any] | str | None): условие отбора.
            params (Params): значения для строкового условия.

        Возвращает:
            tuple[str, Params]: SQL-фрагмент (начинается с ``WHERE`` или пуст)
            и соответствующие ему параметры.

        Исключения:
            TypeError: если тип условия не поддерживается.
        """
        if where is None:
            return "", []

        if isinstance(where, str):
            condition = where.strip()
            if not condition:
                return "", []
            return f" WHERE {condition}", params

        if not isinstance(where, Mapping):
            logger.error(
                "Неподдерживаемый тип условия WHERE: %s", type(where).__name__
            )
            raise TypeError(
                "Условие WHERE должно быть строкой, словарём или None."
            )

        parts: list[str] = []
        values: list[Any] = []

        for column, value in where.items():
            quoted = self._quote_identifier(column)

            if value is None:
                parts.append(f"{quoted} IS NULL")
            elif isinstance(value, (list, tuple, set, frozenset)):
                items = list(value)
                if not items:
                    # Пустой IN-список не должен совпадать ни с одной записью.
                    parts.append("0")
                else:
                    placeholders = ", ".join("?" for _ in items)
                    parts.append(f"{quoted} IN ({placeholders})")
                    values.extend(items)
            else:
                parts.append(f"{quoted} = ?")
                values.append(value)

        if not parts:
            return "", []

        return " WHERE " + " AND ".join(parts), values

    def _require_connection(self) -> sqlite3.Connection:
        """Вернуть активное подключение или возбудить исключение.

        Возвращает:
            sqlite3.Connection: текущее подключение.

        Исключения:
            RuntimeError: если подключение не открыто.
        """
        if self._conn is None:
            logger.error("Операция без активного подключения к базе: %s", self.path)
            raise RuntimeError(
                "Нет активного подключения к базе. "
                "Вызовите connect() или используйте `with DatabaseManager(...) as db:`."
            )
        return self._conn

    @staticmethod
    def rows_to_dicts(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
        """Преобразовать строки результата в список обычных словарей.

        Параметры:
            rows (Iterable[sqlite3.Row]): строки, полученные из базы.

        Возвращает:
            list[dict[str, Any]]: список словарей вида ``{"колонка": значение}``.
        """
        result = [dict(row) for row in rows]
        logger.debug("Преобразовано строк в словари: %d", len(result))
        return result

    # ------------------------------------------------------------------
    # Подключение и отключение
    # ------------------------------------------------------------------

    @property
    def connection(self) -> sqlite3.Connection:
        """Текущее подключение к базе.

        Исключения:
            RuntimeError: если подключение не открыто.
        """
        return self._require_connection()

    @property
    def is_connected(self) -> bool:
        """Признак того, что подключение к базе открыто."""
        return self._conn is not None

    @_logged
    def connect(self) -> sqlite3.Connection:
        """Открыть подключение к базе данных (если оно ещё не открыто).

        При первом вызове создаёт файл базы и родительские папки, настраивает
        режим журнала, таймаут блокировок, внешние ключи и фабрику строк
        (:class:`sqlite3.Row`).

        Возвращает:
            sqlite3.Connection: активное подключение.

        Исключения:
            sqlite3.Error: при ошибке открытия или настройки базы.
        """
        if self._conn is not None:
            logger.debug("Подключение уже открыто: %s", self.path)
            return self._conn

        logger.info("Открытие подключения к базе: %s", self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

        conn = sqlite3.connect(
            str(self.path),
            timeout=self.timeout,
            isolation_level=None,  # ручное управление транзакциями
            check_same_thread=self.check_same_thread,
        )
        conn.row_factory = sqlite3.Row

        try:
            conn.execute(f"PRAGMA journal_mode = {self.journal_mode.upper()}")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute(f"PRAGMA busy_timeout = {int(self.timeout * 1000)}")
            conn.execute(f"PRAGMA foreign_keys = {int(self.foreign_keys)}")
        except sqlite3.Error:
            logger.error(
                "Не удалось настроить подключение к базе: %s", self.path
            )
            conn.close()
            raise

        self._conn = conn
        self._tx_depth = 0
        logger.info(
            "Подключение установлено: %s (журнал=%s, внешние ключи=%s)",
            self.path,
            self.journal_mode,
            "вкл" if self.foreign_keys else "выкл",
        )
        return conn

    @_logged
    def close(self) -> None:
        """Закрыть подключение к базе, если оно открыто.

        Метод безопасно вызывать повторно. Незавершённая транзакция
        откатывается перед закрытием.
        """
        if self._conn is None:
            logger.debug("Закрытие не требуется: подключение не открыто")
            return

        logger.info("Закрытие подключения к базе: %s", self.path)

        try:
            if self._tx_depth:
                logger.debug("Откат незавершённой транзакции перед закрытием")
                self._conn.rollback()
            self._conn.close()
        finally:
            self._conn = None
            self._tx_depth = 0

    @_logged
    def disconnect(self) -> None:
        """Закрыть подключение к базе (синоним :meth:`close`)."""
        self.close()

    @_logged
    def commit(self) -> None:
        """Зафиксировать текущую транзакцию вручную.

        Обычно вызывать не нужно: одиночные запросы фиксируются автоматически,
        а :meth:`transaction` делает это сам.
        """
        logger.debug("Ручная фиксация транзакции: %s", self.path)
        self._require_connection().commit()

    @_logged
    def rollback(self) -> None:
        """Откатить текущую транзакцию вручную."""
        logger.debug("Ручной откат транзакции: %s", self.path)
        self._require_connection().rollback()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Контекстный менеджер транзакции.

        Все операции внутри блока выполняются атомарно: при успешном выходе
        транзакция фиксируется, при исключении — откатывается. Вложенные
        вызовы используют SAVEPOINT, поэтому откат внутреннего блока не
        затрагивает изменения внешнего.

        Пример::

            with db.transaction():
                db.insert("users", {"name": "Иван"})
                db.insert("users", {"name": "Анна"})

        Возвращает:
            Iterator[sqlite3.Connection]: подключение внутри блока ``with``.
        """
        conn = self._require_connection()
        depth = self._tx_depth

        if depth == 0:
            logger.debug("Начало транзакции: %s", self.path)
            conn.execute("BEGIN IMMEDIATE")
        else:
            logger.debug(
                "Начало вложенной транзакции, уровень %d (SAVEPOINT sp_%d)",
                depth + 1,
                depth,
            )
            conn.execute(f"SAVEPOINT sp_{depth}")

        self._tx_depth = depth + 1

        try:
            yield conn
        except BaseException:
            if depth == 0:
                logger.debug("Откат транзакции: %s", self.path)
                conn.execute("ROLLBACK")
            else:
                logger.debug("Откат вложенной транзакции до SAVEPOINT sp_%d", depth)
                conn.execute(f"ROLLBACK TO sp_{depth}")
                conn.execute(f"RELEASE sp_{depth}")
            raise
        else:
            if depth == 0:
                logger.debug("Транзакция зафиксирована: %s", self.path)
                conn.execute("COMMIT")
            else:
                logger.debug("SAVEPOINT sp_%d освобождён", depth)
                conn.execute(f"RELEASE sp_{depth}")
        finally:
            self._tx_depth = depth

    @contextmanager
    def cursor(self) -> Iterator[sqlite3.Cursor]:
        """Контекстный менеджер для курсора.

        Курсор автоматически закрывается при выходе из блока.

        Пример::

            with db.cursor() as cur:
                cur.execute("SELECT 1")

        Возвращает:
            Iterator[sqlite3.Cursor]: новый курсор.
        """
        logger.debug("Открытие курсора: %s", self.path)
        cur = self._require_connection().cursor()
        try:
            yield cur
        finally:
            cur.close()
            logger.debug("Курсор закрыт: %s", self.path)

    # ------------------------------------------------------------------
    # Произвольный SQL
    # ------------------------------------------------------------------

    @_logged
    def execute(self, sql: str, params: Params = ()) -> sqlite3.Cursor:
        """Выполнить один SQL-запрос и вернуть курсор.

        Метод подходит для любых запросов, включая DDL (``CREATE``,
        ``ALTER``, ``DROP``) и ``PRAGMA``. В режиме автоподтверждения
        изменения сохраняются сразу; чтобы объединить несколько запросов,
        используйте :meth:`transaction`.

        Параметры:
            sql (str): текст SQL-запроса с заглушками ``?`` при необходимости.
            params (Params): последовательность (или словарь) значений.

        Возвращает:
            sqlite3.Cursor: курсор выполненного запроса.
        """
        logger.debug("SQL: %s | параметры: %s", _brief(sql, 500), _brief(params))
        return self._require_connection().execute(sql, params)

    @_logged
    def executemany(self, sql: str, seq_of_params: Iterable[Params]) -> int:
        """Выполнить один SQL-запрос для набора параметров.

        Параметры:
            sql (str): текст SQL-запроса.
            seq_of_params (Iterable[Params]): набор наборов параметров.

        Возвращает:
            int: количество затронутых строк (``rowcount``).
        """
        logger.debug("SQL (пакет): %s", _brief(sql, 500))
        cur = self._require_connection().executemany(sql, seq_of_params)
        logger.debug("Пакетный запрос затронул строк: %d", cur.rowcount)
        return cur.rowcount

    @_logged
    def executescript(self, sql_script: str) -> None:
        """Выполнить скрипт из нескольких SQL-команд.

        Скрипт может содержать несколько инструкций, разделённых точкой с
        запятой. Учтите, что SQLite перед выполнением скрипта фиксирует
        текущую транзакцию.

        Параметры:
            sql_script (str): текст скрипта.
        """
        logger.debug("SQL-скрипт: %s", _brief(sql_script, 500))
        self._require_connection().executescript(sql_script)

    @_logged
    def fetch_one(self, sql: str, params: Params = ()) -> sqlite3.Row | None:
        """Выполнить запрос и вернуть одну (первую) строку.

        Параметры:
            sql (str): текст SQL-запроса.
            params (Params): значения для заглушек.

        Возвращает:
            sqlite3.Row | None: строка результата или ``None``, если данных нет.
        """
        logger.debug("SQL (одна строка): %s | параметры: %s", _brief(sql, 500), _brief(params))
        row = self._require_connection().execute(sql, params).fetchone()
        logger.debug("Результат fetch_one: %s", "строка найдена" if row else "пусто")
        return row

    @_logged
    def fetch_all(self, sql: str, params: Params = ()) -> list[sqlite3.Row]:
        """Выполнить запрос и вернуть все строки результата.

        Параметры:
            sql (str): текст SQL-запроса.
            params (Params): значения для заглушек.

        Возвращает:
            list[sqlite3.Row]: список строк (пустой, если данных нет).
        """
        logger.debug("SQL (все строки): %s | параметры: %s", _brief(sql, 500), _brief(params))
        rows = self._require_connection().execute(sql, params).fetchall()
        logger.debug("Результат fetch_all: строк %d", len(rows))
        return rows

    @_logged
    def fetch_value(self, sql: str, params: Params = (), default: Any = None) -> Any:
        """Выполнить запрос и вернуть первое значение первой строки.

        Удобно для агрегатов: ``COUNT(*)``, ``MAX(...)`` и т.п.

        Параметры:
            sql (str): текст SQL-запроса.
            params (Params): значения для заглушек.
            default (Any): значение, если запрос не вернул строк.

        Возвращает:
            Any: первое значение или ``default``.
        """
        row = self.fetch_one(sql, params)
        value = default if row is None else row[0]
        logger.debug("Результат fetch_value: %s", _brief(value))
        return value

    @_logged
    def fetch_column(self, sql: str, params: Params = ()) -> list[Any]:
        """Выполнить запрос и вернуть значения первой колонки списком.

        Параметры:
            sql (str): текст SQL-запроса.
            params (Params): значения для заглушек.

        Возвращает:
            list[Any]: список значений первой колонки.
        """
        column = [row[0] for row in self.fetch_all(sql, params)]
        logger.debug("Результат fetch_column: значений %d", len(column))
        return column

    @_logged
    def fetch_dicts(self, sql: str, params: Params = ()) -> list[dict[str, Any]]:
        """Выполнить запрос и вернуть строки в виде списка словарей.

        Параметры:
            sql (str): текст SQL-запроса.
            params (Params): значения для заглушек.

        Возвращает:
            list[dict[str, Any]]: строки в виде словарей.
        """
        result = self.rows_to_dicts(self.fetch_all(sql, params))
        logger.debug("Результат fetch_dicts: словарей %d", len(result))
        return result

    # ------------------------------------------------------------------
    # Чтение
    # ------------------------------------------------------------------

    @_logged
    def select(
        self,
        table: str,
        columns: str | Iterable[str] = "*",
        *,
        where: Mapping[str, Any] | str | None = None,
        params: Params = (),
        order_by: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[sqlite3.Row]:
        """Прочитать записи из таблицы.

        Параметры:
            table (str): имя таблицы.
            columns (str | Iterable[str]): ``"*"``, список колонок или строка
                с колонками через запятую.
            where (Mapping[str, Any] | str | None): условие отбора — словарь
                равенств или строка с заглушками.
            params (Params): значения для строкового условия ``where``.
            order_by (str | None): сортировка, например ``"name DESC, id"``.
            limit (int | None): максимальное число строк.
            offset (int | None): сколько строк пропустить.

        Возвращает:
            list[sqlite3.Row]: найденные строки.

        Пример::

            db.select("users", ["id", "name"], where={"age": 30}, limit=10)
        """
        sql = f"SELECT {self._quote_columns(columns)} FROM {self._quote_identifier(table)}"

        where_sql, where_params = self._build_where(where, params)
        sql += where_sql

        if order_by:
            sql += f" ORDER BY {self._quote_order_by(order_by)}"

        if limit is not None:
            if int(limit) < 0:
                logger.error("Отрицательный limit: %s", limit)
                raise ValueError("limit не может быть отрицательным.")
            sql += f" LIMIT {int(limit)}"

            if offset is not None:
                if int(offset) < 0:
                    logger.error("Отрицательный offset: %s", offset)
                    raise ValueError("offset не может быть отрицательным.")
                sql += f" OFFSET {int(offset)}"
        elif offset is not None:
            if int(offset) < 0:
                logger.error("Отрицательный offset: %s", offset)
                raise ValueError("offset не может быть отрицательным.")
            sql += f" LIMIT -1 OFFSET {int(offset)}"

        logger.debug("SQL выборки: %s", _brief(sql, 500))
        rows = list(self._require_connection().execute(sql, where_params).fetchall())
        logger.debug(
            "Выборка из %s завершена: строк %d", table, len(rows)
        )
        return rows

    @_logged
    def select_one(
        self,
        table: str,
        columns: str | Iterable[str] = "*",
        *,
        where: Mapping[str, Any] | str | None = None,
        params: Params = (),
        order_by: str | None = None,
    ) -> sqlite3.Row | None:
        """Прочитать одну (первую) запись из таблицы.

        Принимает те же аргументы, что и :meth:`select`, но всегда возвращает
        не более одной строки.

        Возвращает:
            sqlite3.Row | None: найденная строка или ``None``.
        """
        rows = self.select(
            table,
            columns,
            where=where,
            params=params,
            order_by=order_by,
            limit=1,
        )
        row = rows[0] if rows else None
        logger.debug(
            "select_one из %s: %s", table, "строка найдена" if row else "пусто"
        )
        return row

    @_logged
    def count(
        self,
        table: str,
        *,
        where: Mapping[str, Any] | str | None = None,
        params: Params = (),
    ) -> int:
        """Посчитать количество записей в таблице.

        Параметры:
            table (str): имя таблицы.
            where (Mapping[str, Any] | str | None): условие отбора.
            params (Params): значения для строкового условия.

        Возвращает:
            int: количество подходящих записей.
        """
        where_sql, where_params = self._build_where(where, params)
        sql = f"SELECT COUNT(*) FROM {self._quote_identifier(table)}{where_sql}"
        total = int(self.fetch_value(sql, where_params, default=0))
        logger.debug("Количество записей в %s: %d", table, total)
        return total

    @_logged
    def exists(
        self,
        table: str,
        *,
        where: Mapping[str, Any] | str | None = None,
        params: Params = (),
    ) -> bool:
        """Проверить, есть ли в таблице хотя бы одна подходящая запись.

        Параметры:
            table (str): имя таблицы.
            where (Mapping[str, Any] | str | None): условие отбора.
            params (Params): значения для строкового условия.

        Возвращает:
            bool: ``True``, если запись найдена.
        """
        where_sql, where_params = self._build_where(where, params)
        sql = f"SELECT 1 FROM {self._quote_identifier(table)}{where_sql} LIMIT 1"
        found = self.fetch_one(sql, where_params) is not None
        logger.debug("Записи в %s %s", table, "найдены" if found else "не найдены")
        return found

    # ------------------------------------------------------------------
    # Вставка
    # ------------------------------------------------------------------

    @_logged
    def insert(
        self,
        table: str,
        data: Mapping[str, Any],
        *,
        or_ignore: bool = False,
        or_replace: bool = False,
    ) -> int | None:
        """Вставить одну запись в таблицу.

        Параметры:
            table (str): имя таблицы.
            data (Mapping[str, Any]): словарь ``{"колонка": значение}``.
            or_ignore (bool): игнорировать конфликт уникальности
                (``INSERT OR IGNORE``).
            or_replace (bool): заменить конфликтующую запись
                (``INSERT OR REPLACE``).

        Возвращает:
            int | None: ``rowid`` вставленной записи (``None``, если вставка
            была проигнорирована).

        Исключения:
            ValueError: если словарь данных пуст или заданы оба флага сразу.
        """
        if not data:
            logger.error("Попытка вставки пустых данных в %s", table)
            raise ValueError("Словарь данных для вставки не может быть пустым.")
        if or_ignore and or_replace:
            logger.error("Одновременно указаны or_ignore и or_replace")
            raise ValueError("Нельзя одновременно указать or_ignore и or_replace.")

        verb = " OR IGNORE" if or_ignore else " OR REPLACE" if or_replace else ""

        columns = ", ".join(self._quote_identifier(column) for column in data)
        placeholders = ", ".join("?" for _ in data)
        sql = (
            f"INSERT{verb} INTO {self._quote_identifier(table)} "
            f"({columns}) VALUES ({placeholders})"
        )

        logger.debug("SQL вставки: %s | значения: %s", _brief(sql, 500), _brief(list(data.values())))
        cur = self._require_connection().execute(sql, list(data.values()))
        logger.debug(
            "Вставка в %s выполнена: rowid=%s, колонки=%s",
            table,
            cur.lastrowid,
            _brief(list(data)),
        )
        return cur.lastrowid

    @_logged
    def insert_many(
        self,
        table: str,
        rows: Iterable[Mapping[str, Any] | Sequence[Any]],
        columns: Sequence[str] | None = None,
        *,
        or_ignore: bool = False,
    ) -> int:
        """Вставить несколько записей за одну операцию.

        Параметры:
            table (str): имя таблицы.
            rows (Iterable[Mapping[str, Any] | Sequence[Any]]): список словарей
                или последовательностей значений.
            columns (Sequence[str] | None): имена колонок. Обязательны, если
                ``rows`` содержит последовательности вместо словарей.
            or_ignore (bool): игнорировать конфликты уникальности.

        Возвращает:
            int: количество добавленных строк.

        Исключения:
            ValueError: если данных нет или не указаны колонки для
                последовательностей.
        """
        rows = list(rows)
        if not rows:
            logger.debug("insert_many: пустой список данных, вставка пропущена")
            return 0

        first = rows[0]
        if isinstance(first, Mapping):
            column_names = list(first)
        else:
            if not columns:
                logger.error(
                    "insert_many: для последовательностей не переданы columns"
                )
                raise ValueError(
                    "Для последовательностей значений нужно передать columns."
                )
            column_names = list(columns)

        if not column_names:
            logger.error("insert_many: пустой список колонок")
            raise ValueError("Список колонок не может быть пустым.")

        columns_sql = ", ".join(self._quote_identifier(column) for column in column_names)
        placeholders = ", ".join("?" for _ in column_names)
        verb = " OR IGNORE" if or_ignore else ""
        sql = (
            f"INSERT{verb} INTO {self._quote_identifier(table)} "
            f"({columns_sql}) VALUES ({placeholders})"
        )

        if isinstance(first, Mapping):
            values = [tuple(row[column] for column in column_names) for row in rows]
        else:
            values = [tuple(row) for row in rows]

        cur = self._require_connection().executemany(sql, values)
        logger.debug(
            "Пакетная вставка в %s: передано записей %d, затронуто строк %d",
            table,
            len(values),
            cur.rowcount,
        )
        return cur.rowcount

    @_logged
    def upsert(
        self,
        table: str,
        data: Mapping[str, Any],
        conflict_columns: Sequence[str],
        *,
        update_columns: Sequence[str] | None = None,
    ) -> int:
        """Вставить запись или обновить её при конфликте уникальности.

        Реализует конструкцию ``INSERT ... ON CONFLICT (...) DO UPDATE``.

        Параметры:
            table (str): имя таблицы.
            data (Mapping[str, Any]): значения для вставки.
            conflict_columns (Sequence[str]): колонки, по которым определяется
                конфликт (должны иметь ограничение ``UNIQUE``/``PRIMARY KEY``).
            update_columns (Sequence[str] | None): колонки для обновления при
                конфликте. По умолчанию обновляются все переданные в ``data``
                колонки, кроме участвующих в конфликте.

        Возвращает:
            int: ``rowid`` затронутой записи.

        Исключения:
            ValueError: если словарь данных или список конфликтных колонок пуст.
        """
        if not data:
            logger.error("Попытка upsert с пустыми данными в %s", table)
            raise ValueError("Словарь данных для upsert не может быть пустым.")
        if not conflict_columns:
            logger.error("upsert в %s без колонок конфликта", table)
            raise ValueError("Нужно указать хотя бы одну колонку конфликта.")

        columns = ", ".join(self._quote_identifier(column) for column in data)
        placeholders = ", ".join("?" for _ in data)
        conflict_sql = ", ".join(
            self._quote_identifier(column) for column in conflict_columns
        )

        if update_columns is None:
            update_columns = [
                column for column in data if column not in conflict_columns
            ]

        if update_columns:
            assignments = ", ".join(
                f"{self._quote_identifier(column)} = excluded.{self._quote_identifier(column)}"
                for column in update_columns
            )
            action = f"DO UPDATE SET {assignments}"
        else:
            action = "DO NOTHING"

        sql = (
            f"INSERT INTO {self._quote_identifier(table)} ({columns}) "
            f"VALUES ({placeholders}) "
            f"ON CONFLICT ({conflict_sql}) {action}"
        )

        logger.debug("SQL upsert: %s | значения: %s", _brief(sql, 500), _brief(list(data.values())))
        cur = self._require_connection().execute(sql, list(data.values()))
        logger.debug("Upsert в %s выполнен: rowid=%s", table, cur.lastrowid)
        return cur.lastrowid

    # ------------------------------------------------------------------
    # Обновление и удаление
    # ------------------------------------------------------------------

    @_logged
    def update(
        self,
        table: str,
        data: Mapping[str, Any],
        *,
        where: Mapping[str, Any] | str | None = None,
        params: Params = (),
    ) -> int:
        """Обновить записи таблицы.

        Параметры:
            table (str): имя таблицы.
            data (Mapping[str, Any]): новые значения ``{"колонка": значение}``.
            where (Mapping[str, Any] | str | None): условие отбора. Если
                ``None``, будут обновлены **все** записи таблицы.
            params (Params): значения для строкового условия.

        Возвращает:
            int: количество обновлённых строк.

        Исключения:
            ValueError: если словарь данных пуст.
        """
        if not data:
            logger.error("Попытка обновления %s пустыми данными", table)
            raise ValueError("Словарь данных для обновления не может быть пустым.")

        set_sql = ", ".join(
            f"{self._quote_identifier(column)} = ?" for column in data
        )
        where_sql, where_params = self._build_where(where, params)
        sql = f"UPDATE {self._quote_identifier(table)} SET {set_sql}{where_sql}"

        logger.debug("SQL обновления: %s | значения: %s", _brief(sql, 500), _brief(list(data.values())))
        cur = self._require_connection().execute(
            sql, [*data.values(), *where_params]
        )
        logger.debug("Обновление %s: изменено строк %d", table, cur.rowcount)
        return cur.rowcount

    @_logged
    def delete(
        self,
        table: str,
        *,
        where: Mapping[str, Any] | str | None = None,
        params: Params = (),
    ) -> int:
        """Удалить записи из таблицы.

        Параметры:
            table (str): имя таблицы.
            where (Mapping[str, Any] | str | None): условие отбора. Если
                ``None``, будут удалены **все** записи таблицы — для явности
                лучше использовать :meth:`delete_all`.
            params (Params): значения для строкового условия.

        Возвращает:
            int: количество удалённых строк.
        """
        where_sql, where_params = self._build_where(where, params)
        sql = f"DELETE FROM {self._quote_identifier(table)}{where_sql}"

        if where is None:
            logger.warning("Удаление ВСЕХ записей из таблицы %s", table)

        logger.debug("SQL удаления: %s", _brief(sql, 500))
        cur = self._require_connection().execute(sql, where_params)
        logger.debug("Удаление из %s: удалено строк %d", table, cur.rowcount)
        return cur.rowcount

    @_logged
    def delete_all(self, table: str) -> int:
        """Удалить все записи из таблицы.

        Параметры:
            table (str): имя таблицы.

        Возвращает:
            int: количество удалённых строк.
        """
        return self.delete(table)

    # ------------------------------------------------------------------
    # Изучение структуры базы
    # ------------------------------------------------------------------

    @_logged
    def tables(self) -> list[str]:
        """Вернуть список пользовательских таблиц базы.

        Служебные таблицы ``sqlite_*`` в результат не попадают.

        Возвращает:
            list[str]: имена таблиц в алфавитном порядке.
        """
        sql = (
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        result = [str(name) for name in self.fetch_column(sql)]
        logger.debug("Таблицы базы (%d): %s", len(result), ", ".join(result) or "нет")
        return result

    @_logged
    def views(self) -> list[str]:
        """Вернуть список представлений (VIEW) базы.

        Возвращает:
            list[str]: имена представлений в алфавитном порядке.
        """
        sql = "SELECT name FROM sqlite_master WHERE type = 'view' ORDER BY name"
        result = [str(name) for name in self.fetch_column(sql)]
        logger.debug(
            "Представления базы (%d): %s", len(result), ", ".join(result) or "нет"
        )
        return result

    @_logged
    def table_exists(self, table: str) -> bool:
        """Проверить существование таблицы.

        Параметры:
            table (str): имя таблицы.

        Возвращает:
            bool: ``True``, если таблица существует.
        """
        sql = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1"
        found = self.fetch_one(sql, (table,)) is not None
        logger.debug("Таблица %s %s", table, "существует" if found else "не существует")
        return found

    @_logged
    def table_info(self, table: str) -> list[dict[str, Any]]:
        """Вернуть сведения о колонках таблицы.

        Параметры:
            table (str): имя таблицы.

        Возвращает:
            list[dict[str, Any]]: список словарей с ключами ``cid``, ``name``,
            ``type``, ``notnull``, ``dflt_value``, ``pk``.
        """
        sql = f"PRAGMA table_info({self._quote_identifier(table)})"
        info = self.fetch_dicts(sql)
        logger.debug("Колонок в таблице %s: %d", table, len(info))
        return info

    @_logged
    def columns(self, table: str) -> list[str]:
        """Вернуть имена колонок таблицы.

        Параметры:
            table (str): имя таблицы.

        Возвращает:
            list[str]: имена колонок в порядке объявления.
        """
        result = [str(info["name"]) for info in self.table_info(table)]
        logger.debug("Колонки %s: %s", table, ", ".join(result))
        return result

    @_logged
    def indexes(self, table: str) -> list[dict[str, Any]]:
        """Вернуть сведения об индексах таблицы.

        Параметры:
            table (str): имя таблицы.

        Возвращает:
            list[dict[str, Any]]: результат ``PRAGMA index_list``.
        """
        sql = f"PRAGMA index_list({self._quote_identifier(table)})"
        result = self.fetch_dicts(sql)
        logger.debug("Индексов у таблицы %s: %d", table, len(result))
        return result

    @_logged
    def schema(self) -> list[str]:
        """Вернуть SQL-описания всех объектов базы.

        Возвращает:
            list[str]: DDL-выражения таблиц, индексов и представлений.
        """
        sql = "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name"
        result = [str(item) for item in self.fetch_column(sql)]
        logger.debug("Объектов схемы: %d", len(result))
        return result

    @_logged
    def last_insert_id(self) -> int | None:
        """Вернуть ``rowid`` последней вставленной в подключение записи.

        Возвращает:
            int | None: идентификатор последней вставки.
        """
        value = self.fetch_value("SELECT last_insert_rowid()")
        logger.debug("last_insert_rowid: %s", value)
        return value

    @_logged
    def total_changes(self) -> int:
        """Вернуть общее число изменённых строк с момента подключения.

        Возвращает:
            int: количество строк, изменённых командами INSERT, UPDATE, DELETE.
        """
        value = self._require_connection().total_changes
        logger.debug("total_changes: %d", value)
        return value

    # ------------------------------------------------------------------
    # Конструктор таблиц и обслуживание базы
    # ------------------------------------------------------------------

    @_logged
    def create_table(
        self,
        table: str,
        columns: Mapping[str, str] | str,
        *,
        if_not_exists: bool = True,
    ) -> None:
        """Создать таблицу.

        Параметры:
            table (str): имя таблицы.
            columns (Mapping[str, str] | str): либо словарь
                ``{"колонка": "определение"}``, например
                ``{"id": "INTEGER PRIMARY KEY AUTOINCREMENT"}``, либо готовая
                строка с определениями колонок. Имена колонок из словаря
                экранируются автоматически.
            if_not_exists (bool): добавлять ли ``IF NOT EXISTS``.

        Пример::

            db.create_table("users", {
                "id": "INTEGER PRIMARY KEY AUTOINCREMENT",
                "name": "TEXT NOT NULL",
                "created_at": "TEXT DEFAULT CURRENT_TIMESTAMP",
            })
        """
        if isinstance(columns, Mapping):
            if not columns:
                logger.error("Попытка создать таблицу %s без колонок", table)
                raise ValueError("Определение колонок не может быть пустым.")
            body = ", ".join(
                f"{self._quote_identifier(name)} {definition}"
                for name, definition in columns.items()
            )
        else:
            body = columns.strip()
            if not body:
                logger.error("Попытка создать таблицу %s без колонок", table)
                raise ValueError("Определение колонок не может быть пустым.")

        exists = "IF NOT EXISTS " if if_not_exists else ""
        sql = f"CREATE TABLE {exists}{self._quote_identifier(table)} ({body})"
        logger.debug("SQL создания таблицы: %s", _brief(sql, 500))
        self.execute(sql)
        logger.info("Таблица создана: %s", table)

    @_logged
    def drop_table(self, table: str, *, if_exists: bool = True) -> None:
        """Удалить таблицу вместе с её данными.

        Параметры:
            table (str): имя таблицы.
            if_exists (bool): добавлять ли ``IF EXISTS``.
        """
        exists = "IF EXISTS " if if_exists else ""
        sql = f"DROP TABLE {exists}{self._quote_identifier(table)}"
        logger.debug("SQL удаления таблицы: %s", sql)
        self.execute(sql)
        logger.info("Таблица удалена: %s", table)

    @_logged
    def create_index(
        self,
        name: str,
        table: str,
        columns: Sequence[str],
        *,
        unique: bool = False,
        if_not_exists: bool = True,
    ) -> None:
        """Создать индекс по колонкам таблицы.

        Параметры:
            name (str): имя индекса.
            table (str): имя таблицы.
            columns (Sequence[str]): колонки, входящие в индекс.
            unique (bool): создавать ли уникальный индекс.
            if_not_exists (bool): добавлять ли ``IF NOT EXISTS``.

        Исключения:
            ValueError: если список колонок пуст.
        """
        if not columns:
            logger.error("Попытка создать индекс %s без колонок", name)
            raise ValueError("Список колонок индекса не может быть пустым.")

        exists = "IF NOT EXISTS " if if_not_exists else ""
        unique_sql = "UNIQUE " if unique else ""
        columns_sql = ", ".join(
            self._quote_identifier(column) for column in columns
        )
        sql = (
            f"CREATE {unique_sql}INDEX {exists}{self._quote_identifier(name)} "
            f"ON {self._quote_identifier(table)} ({columns_sql})"
        )
        logger.debug("SQL создания индекса: %s", sql)
        self.execute(sql)
        logger.info("Индекс создан: %s (таблица %s)", name, table)

    @_logged
    def vacuum(self) -> None:
        """Пересобрать файл базы и освободить место на диске.

        Операцию нельзя выполнять внутри транзакции.

        Исключения:
            RuntimeError: если вызвано внутри :meth:`transaction`.
        """
        if self._tx_depth:
            logger.error("Попытка выполнить VACUUM внутри транзакции")
            raise RuntimeError("VACUUM нельзя выполнять внутри транзакции.")
        logger.info("VACUUM: начало (%s)", self.path)
        self.execute("VACUUM")
        logger.info("VACUUM: завершено (%s)", self.path)

    @_logged
    def integrity_check(self) -> str:
        """Проверить целостность базы данных.

        Возвращает:
            str: ``"ok"``, если ошибок нет, иначе описание найденных проблем.
        """
        result = str(self.fetch_value("PRAGMA integrity_check", default="unknown"))
        if result != "ok":
            logger.warning("Проверка целостности %s выявила проблемы: %s", self.path, result)
        else:
            logger.debug("Проверка целостности %s: ok", self.path)
        return result

    @_logged
    def optimize(self) -> None:
        """Выполнить ``PRAGMA optimize`` для обновления статистики планировщика."""
        logger.debug("PRAGMA optimize: %s", self.path)
        self.execute("PRAGMA optimize")

    @_logged
    def backup(self, target_path: str | Path) -> Path:
        """Создать полную резервную копию базы в указанный файл.

        Копирование выполняется средствами самого SQLite, поэтому база остаётся
        согласованной даже при активных записях.

        Параметры:
            target_path (str | Path): путь к файлу резервной копии.

        Возвращает:
            Path: абсолютный путь к созданной копии.
        """
        target = Path(target_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)

        logger.info("Создание резервной копии: %s -> %s", self.path, target)
        destination = sqlite3.connect(str(target))
        try:
            self._require_connection().backup(destination)
        finally:
            destination.close()

        logger.info("Резервная копия создана: %s", target)
        return target
