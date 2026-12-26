from core.supervisor import route_expense, route_wealth
from langgraph.graph import END


def test_expense_supervisor_routes_in_order_and_stops_for_review():
    assert route_expense({}) == "parser"
    assert route_expense({"status": "parsed"}) == "matcher"
    assert route_expense({"status": "awaiting_review"}) == "human_review"
    assert route_expense({"status": "reviewed"}) == "persist"
    assert route_expense({"status": "posted"}) == "reporter"
    assert route_expense({"status": "reported"}) == END


def test_wealth_supervisor_routes_through_the_analyst_before_review():
    assert route_wealth({}) == "parser"
    assert route_wealth({"status": "parsed"}) == "wealth_analyst"
    assert route_wealth({"status": "analyzed"}) == "human_review"
    assert route_wealth({"status": "reviewed"}) == "persist"
    assert route_wealth({"status": "posted"}) == END
