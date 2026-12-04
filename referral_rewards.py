import logging

import emoji_ids
import oath_sync
import referrals_db
import subscriptions_db

logger = logging.getLogger(__name__)


def apply_referral_reward(invitee_id: int, notify) -> None:
    result = referrals_db.mark_converted(invitee_id)
    if not result:
        return

    referrer_id = result["referrer_id"]
    milestone = result["milestone_reached"]
    sword = f'<tg-emoji emoji-id="{emoji_ids.SWORD}">⚔️</tg-emoji>'
    text = (
        f"{sword} <b>Твой соратник вступил в сообщество!</b>\n\n"
        f"Всего по твоим приглашениям вступили: <b>{result['converted_count']}</b>."
    )
    if milestone:
        reward = result["reward"]
        diamond = f'<tg-emoji emoji-id="{emoji_ids.DIAMOND}">💎</tg-emoji>'
        text += f"\n\n{diamond} <b>Ты достиг ступени {milestone}!</b>"
        extra_days = reward["extra_days"]
        if extra_days:
            sub = subscriptions_db.extend_subscription(referrer_id, extra_days)
            if sub:
                text += f"\nПрисяга продлена на {extra_days // 30} мес. Действует до {sub['expires_at'][:10]}."
                oath_sync.send_renewed(
                    telegram_id=referrer_id,
                    tier_id=sub["tier_id"],
                    subscription_id=sub["subscription_id"] or f"sub-{referrer_id}",
                    revision=sub["revision"],
                    starts_at=sub["started_at"],
                    expires_at=sub["expires_at"],
                    payment_id=f"referral-milestone-{milestone}",
                )
            else:
                text += "\nБонус на продление учтён, но у тебя сейчас нет активного членства."

        if gift := reward["merch_gift"]:
            text += f"\n🎁 Твоя награда: {gift}. Свяжемся с тобой отдельно."

    try:
        notify(referrer_id, text, parse_mode="HTML")
    except Exception:
        logger.warning("Не удалось уведомить пригласившего telegram_id=%s о конверсии", referrer_id)
