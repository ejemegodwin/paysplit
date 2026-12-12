from datetime import date, datetime

from pydantic import BaseModel


class DashboardWallet(BaseModel):
    id: int
    name: str
    category: str
    balance_kobo: int
    target_amount_kobo: int | None
    target_progress_basis_points: int | None


class DashboardTransaction(BaseModel):
    id: int
    direction: str
    amount_kobo: int
    status: str
    description: str
    created_at: datetime


class DashboardCycle(BaseModel):
    id: int
    cycle_key: str
    amount_kobo: int
    status: str
    execution_type: str
    created_at: datetime


class DashboardResponse(BaseModel):
    currency: str
    salary_account: dict | None
    salary_balance_kobo: int
    salary_received_this_month_kobo: int
    allocated_this_month_kobo: int
    wallet_balance_kobo: int
    expected_salary_day: int | None
    next_expected_salary_date: date | None
    next_expected_split_date: date | None
    expected_dates_are_estimates: bool
    run_now_available: bool
    onboarding_actions: list[str]
    wallets: list[DashboardWallet]
    recent_cycles: list[DashboardCycle]
    recent_transactions: list[DashboardTransaction]
