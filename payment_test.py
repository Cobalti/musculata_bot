import os
import sqlite3
from uuid import uuid4
from contextlib import closing
from telebot.types import LabeledPrice

_user = os.getenv("YOOKASSA_TEST_USER_ID", "")
USER_ID = int(_user) if _user.isascii() and _user.isdecimal() and len(_user) <= 19 else 0
TOKEN = os.getenv("YOOKASSA_TEST_PROVIDER_TOKEN", "")
DB = os.path.join(os.getenv("MUSCULATA_DATA_DIR", "/var/lib/musculata"), "payment-test", "payments.db")
PREFIX = "testpay-"
AMOUNT = 10000
CURRENCY = "RUB"


def enabled():
    parts = TOKEN.split(":")
    return (0 < USER_ID < 2**63 and len(parts) == 3 and parts[0].isascii() and parts[0].isdecimal()
            and parts[1] == "TEST" and bool(parts[2]))


def connect():
    os.makedirs(os.path.dirname(DB), mode=0o700, exist_ok=True)
    db = sqlite3.connect(DB, timeout=10)
    db.execute("""
        CREATE TABLE IF NOT EXISTS invoices (
            payload TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            paid INTEGER NOT NULL DEFAULT 0,
            charge_id TEXT UNIQUE,
            provider_id TEXT UNIQUE
        )
    """)
    return db


def valid(db, payment, user_id):
    return (
        0 < user_id == USER_ID
        and payment.currency == CURRENCY
        and payment.total_amount == AMOUNT
        and db.execute(
            "SELECT 1 FROM invoices WHERE payload=? AND user_id=? AND amount=? AND paid=0",
            (payment.invoice_payload, user_id, AMOUNT)
        ).fetchone() is not None
    )


def register(bot):
    @bot.message_handler(commands=["testpay"])
    def test_invoice(message):
        if not USER_ID or message.chat.type != "private" or message.from_user.id != USER_ID or message.chat.id != USER_ID:
            return

        if not enabled():
            bot.send_message(message.chat.id, "Test token unavailable")
            return

        payload = PREFIX + uuid4().hex

        with closing(connect()) as db, db:
            db.execute(
                "INSERT INTO invoices(payload,user_id,amount) VALUES(?,?,?)",
                (payload, USER_ID, AMOUNT)
            )

        bot.send_invoice(
            message.chat.id,
            title="Тестовый платёж",
            description="Проверка ЮКассы без покупки и выдачи доступа",
            invoice_payload=payload,
            provider_token=TOKEN,
            currency=CURRENCY,
            prices=[LabeledPrice(label="Тест", amount=AMOUNT)],
            start_parameter="payment-test"
        )

    @bot.pre_checkout_query_handler(
        func=lambda q: q.invoice_payload.startswith(PREFIX)
    )
    def test_checkout(query):
        ok = False
        if enabled():
            with closing(connect()) as db:
                ok = valid(db, query, query.from_user.id)

        if ok:
            bot.answer_pre_checkout_query(query.id, ok=True)
        else:
            bot.answer_pre_checkout_query(
                query.id, ok=False,
                error_message="Недействительный тестовый счёт"
            )

    @bot.message_handler(
        content_types=["successful_payment"],
        func=lambda m: m.successful_payment.invoice_payload.startswith(PREFIX)
    )
    def test_success(message):
        if not USER_ID or message.from_user.id != USER_ID:
            return
        payment = message.successful_payment

        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")

            if not valid(db, payment, message.from_user.id):
                return

            if not payment.telegram_payment_charge_id or not payment.provider_payment_charge_id:
                return

            try:
                db.execute(
                    "UPDATE invoices SET paid=1, charge_id=?, provider_id=? WHERE payload=?",
                    (
                        payment.telegram_payment_charge_id,
                        payment.provider_payment_charge_id,
                        payment.invoice_payload
                    )
                )
            except sqlite3.IntegrityError:
                return

        bot.send_message(
            message.chat.id,
            "Тестовая оплата прошла успешно. Подписка и доступ не изменены."
        )
