from __future__ import annotations

RULES: list[tuple[str, tuple[str, ...]]] = [
    ("income", ("salary", "payroll", "工资", "薪金")),
    ("transfer", ("transfer", "top up", "top-up", "充值", "转账", "轉賬", "wallet")),
    ("housing", ("rent", "租金", "management fee")),
    ("groceries", ("parknshop", "wellcome", "grocery", "超市", "日用品")),
    ("dining", ("haidilao", "海底捞", "starbucks", "星巴克", "luckin", "meituan", "美团", "茶餐厅", "restaurant", "cafe", "coffee", "外卖")),
    ("transport", ("mtr", "octopus", "八达通", "taxi", "uber")),
    ("utilities", ("china mobile", "中国移动", "electric", "water", "gas", "clp")),
    ("subscriptions", ("netflix", "spotify", "icloud", "gym", "fitness", "pure")),
    ("shopping", ("taobao", "apple", "uniqlo", "amazon")),
    ("fees", ("fee", "interest", "手续费")),
]


def categorize(merchant: str, description: str) -> str:
    blob = f"{merchant} {description}".lower()
    for category, needles in RULES:
        if any(needle in blob for needle in needles):
            return category
    return "other"
