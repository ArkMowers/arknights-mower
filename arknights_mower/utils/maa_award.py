"""MAA 领取奖励中按游戏日检查的活动和按月兑换的凭证商品。"""

from datetime import date

DAILY_REWARDS = ("recruit", "orundum", "mining", "specialaccess", "signinevent")
TICKET_MILESTONES = {
    "MonthlyGreenTicketCompleted": (
        "green_ticket_floor1",
        "green_ticket_floor2_headhunting_permit",
        "green_ticket_floor2_recruitment_permit",
    ),
    "MonthlyYellowTicketCompleted": (
        "yellow_ticket_headhunting_permit",
        "yellow_ticket_module_data_block",
    ),
    "MonthlyRedTicketCompleted": ("red_ticket_module_data_block",),
}
MONTHLY_EXCHANGES = tuple(key for items in TICKET_MILESTONES.values() for key in items)
AWARD_CHECKS = DAILY_REWARDS + MONTHLY_EXCHANGES


def maa_check_done(key: str, recorded: date | None, game_day: date) -> bool:
    if key in MONTHLY_EXCHANGES:
        return type(recorded) is date and recorded.replace(day=1) == game_day.replace(
            day=1
        )
    return recorded == game_day
