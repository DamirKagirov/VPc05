"""Пример использования модуля :mod:`db` для работы с SQLite3.

Запуск::

    .\\.venv\\Scripts\\python.exe main.py

Скрипт показывает полный цикл работы с базой ``database/VPc05.sqlite``:
создание файла и схемы, вставку, чтение, обновление, upsert, транзакции с
откатом, удаление (включая каскадное), проверку структуры и резервное
копирование. Пример можно запускать повторно — демонстрационные записи в
начале удаляются и создаются заново.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from db import DatabaseManager

# Настройка логирования: модуль db пишет события через стандартный logging.
# Замените INFO на DEBUG, чтобы увидеть все SQL-запросы и время выполнения.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)

# Путь к базе считается относительно самого скрипта, а не текущей папки,
# поэтому пример работает при запуске из любого места.
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "database" / "VPc05.sqlite"
BACKUP_PATH = BASE_DIR / "database" / "VPc05_backup.sqlite"

# E-mail демонстрационных пользователей: по ним пример очищает старые данные.
DEMO_EMAILS = [
    "ivan@example.com",
    "anna@example.com",
    "peter@example.com",
    "temp@example.com",
]


def print_section(title: str) -> None:
    """Напечатать заголовок раздела, чтобы вывод было удобно читать.

    Параметры:
        title (str): название раздела.
    """
    print(f"\n=== {title} ===")


def print_users(rows: Iterable[sqlite3.Row]) -> None:
    """Напечатать пользователей в виде простой таблицы.

    Параметры:
        rows (Iterable[sqlite3.Row]): строки с колонками id, name, email,
            age, city.
    """
    print(f"  {'id':<3} {'имя':<15} {'email':<22} {'возраст':<8} город")
    for row in rows:
        print(
            f"  {row['id']:<3} {row['name']:<15} {row['email']:<22} "
            f"{row['age']:<8} {row['city']}"
        )


def main() -> None:
    """Выполнить демонстрацию всех основных операций с базой данных."""
    print_section("Подготовка базы данных")
    print(f"  Путь к базе: {DB_PATH}")

    # Контекстный менеджер сам вызывает connect() при входе и close() при
    # выходе, поэтому отдельный вызов подключения не нужен.
    with DatabaseManager(DB_PATH) as db:
        print(f"  Подключение открыто: {db.is_connected}")

        # --------------------------------------------------------------
        # 1. Схема: таблицы и индексы создаются только при необходимости.
        # --------------------------------------------------------------
        print_section("Создание таблиц")

        db.create_table(
            "users",
            {
                "id": "INTEGER PRIMARY KEY AUTOINCREMENT",
                "name": "TEXT NOT NULL",
                "email": "TEXT NOT NULL UNIQUE",
                "age": "INTEGER",
                "city": "TEXT",
                "created_at": "TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP",
            },
        )
        db.create_table(
            "orders",
            {
                "id": "INTEGER PRIMARY KEY AUTOINCREMENT",
                "user_id": "INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE",
                "title": "TEXT NOT NULL",
                "amount": "REAL NOT NULL DEFAULT 0",
                "created_at": "TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP",
            },
        )
        db.create_index("idx_users_city", "users", ["city"])
        db.create_index("idx_orders_user_id", "orders", ["user_id"])

        print(f"  Таблицы в базе: {db.tables()}")

        # --------------------------------------------------------------
        # 2. Очистка прошлых демонстрационных данных.
        #    Удаление пользователя каскадно удаляет его заказы.
        # --------------------------------------------------------------
        print_section("Очистка старых демо-данных")
        removed = db.delete("users", where={"email": DEMO_EMAILS})
        print(f"  Удалено пользователей: {removed}")

        # --------------------------------------------------------------
        # 3. Вставка данных.
        # --------------------------------------------------------------
        print_section("Вставка данных")

        ivan_id = db.insert(
            "users",
            {
                "name": "Иван Петров",
                "email": "ivan@example.com",
                "age": 30,
                "city": "Москва",
            },
        )
        print(f"  Добавлен Иван, id={ivan_id}")

        inserted = db.insert_many(
            "users",
            [
                {
                    "name": "Анна Смирнова",
                    "email": "anna@example.com",
                    "age": 26,
                    "city": "Санкт-Петербург",
                },
                {
                    "name": "Пётр Иванов",
                    "email": "peter@example.com",
                    "age": 35,
                    "city": "Екатеринбург",
                },
            ],
        )
        print(f"  Пакетно добавлено пользователей: {inserted}")

        # email уникален, поэтому upsert обновит существующую запись Анны.
        db.upsert(
            "users",
            {
                "name": "Анна Смирнова",
                "email": "anna@example.com",
                "age": 27,
                "city": "Новосибирск",
            },
            conflict_columns=["email"],
        )
        print("  Upsert Анны выполнен: город изменён на Новосибирск")

        anna_id = db.fetch_value(
            "SELECT id FROM users WHERE email = ?", ("anna@example.com",)
        )
        peter_id = db.fetch_value(
            "SELECT id FROM users WHERE email = ?", ("peter@example.com",)
        )
        assert anna_id is not None and peter_id is not None

        # Дату можно передавать объектом datetime — модуль сохранит её в ISO.
        db.insert(
            "orders",
            {
                "user_id": ivan_id,
                "title": "Клавиатура",
                "amount": 5990.00,
                "created_at": datetime(2026, 12, 6, 10, 30),
            },
        )
        db.insert_many(
            "orders",
            [
                {"user_id": ivan_id, "title": "Мышь", "amount": 1990.00},
                {"user_id": anna_id, "title": "Монитор", "amount": 24990.00},
                {"user_id": peter_id, "title": "Наушники", "amount": 7990.00},
            ],
        )
        print(f"  Добавлено заказов: {db.count('orders')}")

        # --------------------------------------------------------------
        # 4. Чтение данных.
        # --------------------------------------------------------------
        print_section("Чтение данных")

        users = db.select(
            "users",
            ["id", "name", "email", "age", "city"],
            order_by="name",
        )
        print(f"  Все пользователи ({len(users)}):")
        print_users(users)

        ivan = db.select_one("users", where={"email": "ivan@example.com"})
        print(f"  Иван через select_one: {dict(ivan) if ivan else 'не найден'}")

        summary = db.fetch_dicts(
            """
            SELECT u.name AS user, o.title, o.amount
            FROM orders AS o
            JOIN users AS u ON u.id = o.user_id
            ORDER BY o.amount DESC
            """
        )
        print(f"  Заказы с именами покупателей ({len(summary)}):")
        for item in summary:
            print(f"    {item['user']}: {item['title']} — {item['amount']:.2f} ₽")

        print(f"  Всего пользователей: {db.count('users')}")
        print(
            "  Есть ли Анна в базе: "
            f"{db.exists('users', where={'email': 'anna@example.com'})}"
        )

        # --------------------------------------------------------------
        # 5. Обновление данных (словарь и SQL-условие).
        # --------------------------------------------------------------
        print_section("Обновление данных")

        changed = db.update(
            "users",
            {"age": 31, "city": "Казань"},
            where={"email": "ivan@example.com"},
        )
        print(f"  Обновлено пользователей: {changed}")

        changed = db.update(
            "orders",
            {"amount": 6490.00},
            where="user_id = ? AND title = ?",
            params=(ivan_id, "Клавиатура"),
        )
        print(f"  Обновлено заказов: {changed}")

        ivan = db.select_one("users", where={"id": ivan_id})
        print(f"  Иван после обновления: {dict(ivan) if ivan else 'не найден'}")

        # --------------------------------------------------------------
        # 6. Транзакция с ошибкой: все изменения внутри блока откатываются.
        # --------------------------------------------------------------
        print_section("Транзакция и откат")

        try:
            with db.transaction():
                db.insert(
                    "users",
                    {
                        "name": "Временный пользователь",
                        "email": "temp@example.com",
                        "age": 20,
                        "city": "Тула",
                    },
                )
                # Искусственная ошибка: обе вставки внутри блока откатятся.
                raise RuntimeError("аварийное завершение демонстрации")
        except RuntimeError as error:
            print(f"  Транзакция отменена: {error}")

        print(
            "  Временная запись сохранилась: "
            f"{db.exists('users', where={'email': 'temp@example.com'})}"
        )

        # --------------------------------------------------------------
        # 7. Удаление данных.
        # --------------------------------------------------------------
        print_section("Удаление данных")

        peter_orders_before = db.count("orders", where={"user_id": peter_id})
        db.delete("users", where={"email": "peter@example.com"})
        peter_orders_after = db.count("orders", where={"user_id": peter_id})
        print(
            f"  Удалён Пётр; его заказов было {peter_orders_before}, "
            f"осталось {peter_orders_after} (каскадное удаление)"
        )

        deleted_orders = db.delete(
            "orders",
            where={"user_id": ivan_id, "title": "Мышь"},
        )
        print(f"  Удалено заказов «Мышь»: {deleted_orders}")

        print(f"  Осталось пользователей: {db.count('users')}")
        print(f"  Осталось заказов: {db.count('orders')}")

        # --------------------------------------------------------------
        # 8. Служебная информация и резервная копия.
        # --------------------------------------------------------------
        print_section("Структура и обслуживание")

        print(f"  Таблицы: {db.tables()}")
        print(f"  Колонки users: {db.columns('users')}")
        print(f"  Индексы users: {[index['name'] for index in db.indexes('users')]}")
        print(f"  Проверка целостности: {db.integrity_check()}")
        print(f"  Изменено строк за сессию: {db.total_changes()}")

        backup_path = db.backup(BACKUP_PATH)
        print(f"  Резервная копия: {backup_path}")

    # После выхода из блока with подключение закрыто автоматически.
    print_section("Готово")
    print(f"  Подключение после выхода из with: {db.is_connected}")


if __name__ == "__main__":
    main()
