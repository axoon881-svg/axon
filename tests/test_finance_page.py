from fastapi.testclient import TestClient

from factory import accounts, billing, db, main


def test_finance_page_shows_balances_and_records_payments(tmp_path):
    db_path = tmp_path / "t.db"
    conn = db.connect(db_path)
    a = accounts.create_client(conn, "Aziz", "a@example.com", "Nukus Coffee", "longpassword")
    b = accounts.create_client(conn, "Elif", "e@example.com", "Okul", "longpassword")
    paid_inv = billing.choose_plan(conn, a, "business")
    billing.record_payment(conn, paid_inv, "test")
    open_inv = billing.choose_plan(conn, b, "starter")

    client = TestClient(main.create_app(db_path=db_path, files_root=tmp_path, run_in_thread=False))
    page = client.get("/finance").text
    assert "Monthly recurring revenue" in page and "$19" in page          # MRR from Aziz
    assert "Elif" in page and "$10.00" in page                            # Elif owes 10
    assert "test mode" in page

    r = client.post(f"/finance/invoices/{open_inv}/paid", data={"method": "bank_transfer", "reference": "TX-77"},
                    follow_redirects=False)
    assert r.status_code == 303
    pay = conn.execute("SELECT method, reference, recorded_by FROM payments WHERE invoice_id = ?", (open_inv,)).fetchone()
    assert tuple(pay) == ("bank_transfer", "TX-77", "owner")
    assert billing.summary(conn)["receivable"] == 0

    again = client.post(f"/finance/invoices/{open_inv}/paid", data={"method": "cash"}, follow_redirects=False)
    assert "error=" in again.headers["location"]                          # can't pay twice

    client.post("/finance/payables", data={"vendor": "Hosting", "amount": "12,50", "due_at": "2026-12-20"})
    assert billing.summary(conn)["payable"] == 12.5
    pid = conn.execute("SELECT id FROM payables").fetchone()[0]
    client.post(f"/finance/payables/{pid}/pay")
    assert billing.summary(conn)["payable"] == 0
