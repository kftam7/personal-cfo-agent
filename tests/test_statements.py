from datetime import datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook

from core.rules import classify_records
from core.uploads import safe_upload_name
from expenses.parsers import detect_source_kind, parse_file
from expenses.statements import parse_boc_text, parse_credit_card_text, parse_hangseng_text, parse_mortgage_advice


def test_xlsx_uploads_are_allowed():
    assert safe_upload_name("weixin_bill.xlsx") == "weixin_bill.xlsx"


def test_alipay_export_reads_gb18030_and_signed_columns(tmp_path: Path):
    text = "\n".join(
        [
            "#支付宝账务明细查询",
            "#账号：[demo]",
            "账务流水号,业务流水号,商户订单号,商品名称,发生时间,对方账号,收入金额（+元）,支出金额（-元）,账户余额（元）,交易渠道,业务类型,备注",
            "A1\t,B1\t,C1\t,示例面馆\t,2026-11-03 12:00:00,shop\t,0.00,-18.50,10.00,支付宝,在线支付,\t",
            "A2\t,B2\t,C2\t,\t,2026-11-10 08:08:10,bank\t,0.00,-100.00,10.00,支付宝,提现,\t",
            "#支出合计：2笔",
        ]
    )
    path = tmp_path / "alipay_expenses.csv"
    path.write_bytes(text.encode("gb18030"))
    rows = parse_file(path)
    assert len(rows) == 2
    assert rows[0]["amount"] == Decimal("-18.5000")
    assert rows[0]["currency"] == "CNY"
    assert rows[0]["merchant_raw"] == "示例面馆"
    assert rows[1]["category"] == "transfer"


def test_wechat_csv_keeps_explicit_currency(tmp_path: Path):
    path = tmp_path / "wechat_pay.csv"
    path.write_text(
        "交易时间,交易对方,商品,收/支,金额(元),币种,账户,交易单号\n"
        "2026-11-02 09:14:00,WeChat Wallet,零钱充值 top up,收入,2000.00,HKD,WeChat Pay,WX-1\n",
        encoding="utf-8",
    )
    rows = parse_file(path)
    assert rows[0]["currency"] == "HKD"
    assert rows[0]["amount"] == Decimal("2000.0000")


def test_wechat_xlsx_reads_direction_and_payment_method(tmp_path: Path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["微信支付账单明细"])
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    sheet.append([datetime(2026, 11, 4, 9, 30), "商户消费", "示例超市", "蔬菜", "支出", 12.5, "中国银行储蓄卡(0000)", "支付成功", "WX1", "M1", "/"])
    sheet.append([datetime(2026, 11, 4, 10, 0), "示例超市-退款", "示例超市", "蔬菜", "收入", 1.5, "中国银行储蓄卡(0000)", "已退款", "WX2", "M2", "/"])
    path = tmp_path / "weixin_expenses.xlsx"
    workbook.save(path)
    rows = parse_file(path)
    assert len(rows) == 2
    assert rows[0]["amount"] == Decimal("-12.5000")
    assert rows[0]["currency"] == "CNY"
    assert rows[0]["payment_method"].startswith("中国银行")
    assert rows[1]["amount"] == Decimal("1.5000")


def test_boc_pdf_text_keeps_wrapped_merchant():
    text = """
[page 1]
记账日期 记账时间 币别 金额 余额 交易名称 渠道 网点名称 附言 对方账户名 对方卡号/账号 对方开户行
2026-11-30 13:25:52 人民币 -32.80 2,281.44 网上快捷支付 银企对接 ------------------- 财付通-示例米线 财付通-示例米
线
Z2004944000010N -------------------
2026-11-26 15:59:33 人民币 -865.48 2,597.63 无卡支付 卡组织线上/无
卡交易
------------------- ---------- 示例税务局
102310093110033 -------------------
"""
    rows = parse_boc_text(text, "boc.pdf")
    assert len(rows) == 2
    assert rows[0]["merchant_raw"] == "财付通-示例米线"
    assert rows[0]["amount"] == Decimal("-32.8000")
    assert rows[0]["occurred_at"] == datetime(2026, 11, 30, 13, 25, 52)
    assert rows[1]["merchant_raw"] == "示例税务局"
    assert rows[1]["currency"] == "CNY"


def test_credit_card_pdf_text_reads_payment_and_foreign_charge():
    text = """
NEW ACTIVITY
  26 NOV 2026  27 NOV 2026 E-BANKING PYMT - THANK YOU           662.00-
  18 NOV 2026  19 NOV 2026 SAMPLE CLOUD               PALO ALTO      US           120.00
(FOREIGN CURRENCY AMOUNT: USD 12.00)
(EXCHANGE RATE*: 7.987500)
"""
    rows = parse_credit_card_text(text, "card.pdf")
    assert len(rows) == 2
    assert rows[0]["amount"] == Decimal("662.0000")
    assert rows[0]["category"] == "transfer"
    assert rows[1]["amount"] == Decimal("-120.0000")
    assert "USD 12.00" in rows[1]["description"]
    assert rows[1]["currency"] == "HKD"


def test_hangseng_pdf_text_uses_balance_to_sign_amounts():
    text = """
Statement Date 9 Dec 2026
TRANSACTION HISTORY
Integrated Account Statement Savings
Date Transaction Details Deposit Withdrawal Balance
( DR=Debit  )
9 Nov B/F BALANCE 100.00
20 Nov INSTALMENT LOAN REPAYMENT 40.00 60.00
26 Nov CREDIT INTEREST 1.50 61.50
Integrated Account Statement Savings
2 Dec SAMPLE TRANSFER 10.00 51.50
9 Dec C/F BALANCE 51.50
Integrated Account Current
9 Nov B/F BALANCE 20.00
30 Nov BANK CHARGE 5.00 15.00
9 Dec C/F BALANCE 15.00
"""
    rows = parse_hangseng_text(text, "hsb.pdf")
    assert [row["amount"] for row in rows] == [
        Decimal("-40.0000"),
        Decimal("1.5000"),
        Decimal("-10.0000"),
        Decimal("-5.0000"),
    ]
    assert rows[0]["category"] == "housing"
    assert rows[1]["category"] == "income"
    assert rows[2]["occurred_at"] == datetime(2026, 12, 2)
    assert detect_source_kind("HSB_expenses.pdf", "Credit Cards\nTRANSACTION HISTORY") == "hangseng"


def test_mortgage_advice_reads_ocr_text_with_split_labels():
    text = """
Date日期:19Nov2026
Nextinstalmentduedate
: 19 Dec 2026
Next instalment amount
:HKD11,463.70
Scheduleoutstandingbalance on19Nov2026
:HKD2,447,674.48
"""
    rows = parse_mortgage_advice(text, "mortgage.pdf")
    assert rows[0]["amount"] == Decimal("-11463.7000")
    assert rows[0]["occurred_at"] == datetime(2026, 12, 19)


def test_mortgage_advice_uses_next_instalment_not_balance():
    text = """
Date : 19 Nov 2026
Next instalment due date 219 Dec 2026
Next instalment amount : HKD11,463.70
Schedule outstanding balance on 19 Nov 2026 : HKD2, 447,674.48
"""
    rows = parse_mortgage_advice(text, "mortgage.pdf")
    assert len(rows) == 1
    assert rows[0]["amount"] == Decimal("-11463.7000")
    assert rows[0]["occurred_at"] == datetime(2026, 12, 19)
    assert rows[0]["category"] == "housing"
    assert "2,447,674.48" in rows[0]["description"]


def test_wallet_funding_marks_bank_row_duplicate():
    rows = [
        {
            "source_row_key": "wallet",
            "source_kind": "wechat",
            "occurred_at": datetime(2026, 11, 4, 9, 30),
            "merchant_raw": "示例超市",
            "merchant_normalized": "示例超市",
            "description": "商户消费 · 中国银行储蓄卡",
            "payment_method": "中国银行储蓄卡(0000)",
            "amount": Decimal("-12.50"),
            "amount_base": Decimal("-13.56"),
            "currency": "CNY",
            "account": "WeChat Pay",
            "category": "groceries",
            "citation": "wechat:row 2",
        },
        {
            "source_row_key": "bank",
            "source_kind": "boc",
            "occurred_at": datetime(2026, 11, 4, 9, 31),
            "merchant_raw": "财付通-示例超市",
            "merchant_normalized": "示例超市",
            "description": "网上快捷支付 财付通-示例超市",
            "amount": Decimal("-12.50"),
            "amount_base": Decimal("-13.56"),
            "currency": "CNY",
            "account": "Bank of China",
            "category": "groceries",
            "citation": "boc:row 1",
        },
        {
            "source_row_key": "ride-1",
            "source_kind": "alipay",
            "occurred_at": datetime(2026, 11, 5, 8, 0),
            "merchant_raw": "示例单车",
            "merchant_normalized": "示例单车",
            "description": "骑行",
            "amount": Decimal("-1.50"),
            "amount_base": Decimal("-1.63"),
            "currency": "CNY",
            "account": "Alipay",
            "category": "transport",
            "citation": "alipay:1",
        },
        {
            "source_row_key": "ride-2",
            "source_kind": "alipay",
            "occurred_at": datetime(2026, 11, 5, 18, 0),
            "merchant_raw": "示例单车",
            "merchant_normalized": "示例单车",
            "description": "骑行",
            "amount": Decimal("-1.50"),
            "amount_base": Decimal("-1.63"),
            "currency": "CNY",
            "account": "Alipay",
            "category": "transport",
            "citation": "alipay:2",
        },
    ]
    classified = {row["source_row_key"]: row for row in classify_records(rows, [])}
    assert classified["bank"]["classification"] == "duplicate"
    assert classified["wallet"]["classification"] == "new"
    assert classified["ride-1"]["classification"] == "new"
    assert classified["ride-2"]["classification"] == "new"
