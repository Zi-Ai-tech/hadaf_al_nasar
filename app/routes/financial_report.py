from flask import Blueprint, render_template, request, jsonify, current_app
from flask_login import login_required
from datetime import datetime, date
from sqlalchemy import func, extract

financial_report_bp = Blueprint('financial_report', __name__)


def get_expense_model():
    from app.models.wps.expense import Expense
    return Expense


def get_income_model():
    from app.models.wps.income import Income
    return Income


def get_salary_model():
    from app.models.wps.salary import Salary
    return Salary


def _enum_value(v):
    """Return .value for enums, otherwise the raw value."""
    return v.value if hasattr(v, 'value') else v


def _get_type_maps():
    """Safely build {value: Pretty Label} maps for enum types."""
    expense_types, income_types = {}, {}
    try:
        from app.constants import ExpenseType, IncomeType
        expense_types = {e.value: e.value.replace('_', ' ').title() for e in ExpenseType}
        income_types = {i.value: i.value.replace('_', ' ').title() for i in IncomeType}
    except Exception as ex:
        current_app.logger.warning("Could not load enums: %s", ex)
    return expense_types, income_types


@financial_report_bp.route('/financial-report')
@login_required
def financial_report():
    """Financial report dashboard."""
    Expense = get_expense_model()
    Income = get_income_model()
    Salary = get_salary_model()

    month = request.args.get('month', type=int)
    year = request.args.get('year', type=int) or datetime.now().year

    try:
        # ---------- Expenses & Incomes ----------
        expense_query = Expense.query
        income_query = Income.query

        if year:
            expense_query = expense_query.filter(
                extract('year', Expense.expense_date) == year
            )
            income_query = income_query.filter(
                extract('year', Income.income_date) == year
            )
        if month:
            expense_query = expense_query.filter(
                extract('month', Expense.expense_date) == month
            )
            income_query = income_query.filter(
                extract('month', Income.income_date) == month
            )

        all_expenses = expense_query.order_by(
            Expense.expense_date.desc()
        ).limit(50).all()
        all_incomes = income_query.order_by(
            Income.income_date.desc()
        ).limit(50).all()

        # Grouped totals (safe on enums or raw strings)
        expense_totals = {}
        for et, total in expense_query.with_entities(
            Expense.expense_type, func.sum(Expense.total_amount)
        ).group_by(Expense.expense_type).all():
            if et is not None and total is not None:
                expense_totals[_enum_value(et)] = float(total)

        income_totals = {}
        for it, total in income_query.with_entities(
            Income.income_type, func.sum(Income.total_amount)
        ).group_by(Income.income_type).all():
            if it is not None and total is not None:
                income_totals[_enum_value(it)] = float(total)

        total_income = sum(income_totals.values())

        # ─────────────────────────────────────────────────────────
        # Pending amount — money invoiced but not yet received.
        #
        # This is NOT the same as (total_income_billed − total_income).
        # The difference matters when an invoice has been overpaid, or
        # when there are leftover small balances. Computing directly
        # from Invoice guarantees the number is exactly what's still
        # owed, matching the dashboard's "Outstanding Balance" card.
        # ─────────────────────────────────────────────────────────
        from app import db as _db
        from app.models.finance.invoice import Invoice as _Invoice

        _OUTSTANDING = getattr(
            _Invoice, 'OUTSTANDING_STATUSES',
            ['pending', 'sent', 'partial', 'overdue'],
        )

        pending_q = _db.session.query(
            func.coalesce(
                func.sum(
                    _Invoice.total_amount - func.coalesce(_Invoice.amount_paid, 0)
                ),
                0,
            )
        ).filter(_Invoice.status.in_(_OUTSTANDING))

        if year:
            pending_q = pending_q.filter(
                extract('year', _Invoice.issue_date) == year
            )
        if month:
            pending_q = pending_q.filter(
                extract('month', _Invoice.issue_date) == month
            )

        pending_amount = float(pending_q.scalar() or 0)

        # ---------- Salaries ----------
        # NOTE: filter on Salary.year / Salary.month (own columns),
        # NOT payment_date, otherwise PENDING/PROCESSED salaries are dropped.
        salary_query = Salary.query
        if year:
            salary_query = salary_query.filter(Salary.year == year)
        if month:
            salary_query = salary_query.filter(Salary.month == month)
        salary_data = salary_query.all()
        salary_totals = {
            'count': len(salary_data),
            'net_salary': float(sum((s.net_salary or 0) for s in salary_data)),
            'gross_salary': float(sum((s.gross_salary or 0) for s in salary_data)),
            'deductions': float(sum((s.total_deductions or 0) for s in salary_data)),
        }

        if salary_totals['net_salary'] > 0:
            expense_totals['salary'] = (
                expense_totals.get('salary', 0.0) + salary_totals['net_salary']
            )
        # Recompute totals now that salary is folded in
        total_expenses = sum(expense_totals.values())
        profit = total_income - total_expenses 

        report = {
            'total_income': total_income,
            'pending_amount': pending_amount,
            'total_expenses': total_expenses,
            'profit': profit,
            'expense_totals': expense_totals,
            'income_totals': income_totals,
            'all_expenses': all_expenses,
            'all_incomes': all_incomes,
            'salary_report': {
                'totals': salary_totals,
                'data': salary_data[:10],
            },
            'period': {
                'month': month,
                'year': year,
                'month_name': datetime(year, month, 1).strftime('%B') if month else None,
            },
        }

        expense_types, income_types = _get_type_maps()

        return render_template(
            'employee/financial_report.html',
            report=report,
            now=datetime.now(),
            expense_types=expense_types,
            income_types=income_types,
            current_year=datetime.now().year,
            date=date,
        )

    except Exception as e:
        # Log the REAL traceback
        current_app.logger.exception("Financial report failed: %s", e)

        expense_types, income_types = _get_type_maps()

        empty_report = {
            'total_income': 0,
            'total_expenses': 0,
            'profit': 0,
            'expense_totals': {},
            'income_totals': {},
            'all_expenses': [],
            'all_incomes': [],
            'salary_report': {
                'totals': {'count': 0, 'net_salary': 0, 'gross_salary': 0, 'deductions': 0},
                'data': [],
            },
            'period': {'month': month, 'year': year, 'month_name': None},
        }

        return render_template(
            'employee/financial_report.html',
            report=empty_report,
            now=datetime.now(),
            expense_types=expense_types,
            income_types=income_types,
            current_year=datetime.now().year,
            error=str(e),
            date=date,
        )


@financial_report_bp.route('/api/financial-summary')
@login_required
def financial_summary_api():
    """API endpoint for financial summary (for dashboards)."""
    Expense = get_expense_model()
    Income = get_income_model()

    try:
        now = datetime.now()
        year = request.args.get('year', now.year, type=int)
        month = request.args.get('month', now.month, type=int)

        start_date = date(year, month, 1)
        end_date = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)

        expenses = Expense.query.filter(
            Expense.expense_date >= start_date,
            Expense.expense_date < end_date,
        ).all()
        incomes = Income.query.filter(
            Income.income_date >= start_date,
            Income.income_date < end_date,
        ).all()

        total_expenses = float(sum(e.total_amount for e in expenses))
        total_income = float(sum(i.total_amount for i in incomes))

        expense_by_type = {}
        for e in expenses:
            k = _enum_value(e.expense_type)
            expense_by_type[k] = expense_by_type.get(k, 0) + float(e.total_amount)

        income_by_type = {}
        for i in incomes:
            k = _enum_value(i.income_type)
            income_by_type[k] = income_by_type.get(k, 0) + float(i.total_amount)

        return jsonify({
            'success': True,
            'summary': {
                'total_income': total_income,
                'total_expenses': total_expenses,
                'profit': total_income - total_expenses,
                'profit_margin': ((total_income - total_expenses) / total_income * 100)
                                 if total_income > 0 else 0,
            },
            'expense_breakdown': expense_by_type,
            'income_breakdown': income_by_type,
            'period': {
                'year': year,
                'month': month,
                'month_name': start_date.strftime('%B'),
            },
        })
    except Exception as e:
        current_app.logger.exception("Financial summary API failed: %s", e)
        return jsonify({'success': False, 'message': str(e)}), 500