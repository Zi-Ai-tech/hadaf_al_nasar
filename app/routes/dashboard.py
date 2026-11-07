#C:\Users\PC\hadaf_al_nasar\app\routes\dashboard.py
from flask import Blueprint, render_template, request, jsonify, current_app, url_for
from flask_login import login_required, current_user
from sqlalchemy import func, text, or_
from datetime import datetime, date, timedelta
import traceback

dashboard_bp = Blueprint('dashboard', __name__)


# ──────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────
def _enum_value(v):
    return v.value if hasattr(v, 'value') else v


def _safe_url(endpoint, **kwargs):
    try:
        return url_for(endpoint, **kwargs)
    except Exception:
        return '#'


def _period_range(period):
    today = date.today()
    if period == 'today':
        return today, today
    if period == 'month':
        return date(today.year, today.month, 1), today
    if period == 'year':
        return date(today.year, 1, 1), today
    return None, None


def _prev_period_range(period):
    today = date.today()
    if period == 'today':
        prev = today - timedelta(days=1)
        return prev, prev
    if period == 'month':
        first = date(today.year, today.month, 1)
        prev_end = first - timedelta(days=1)
        return date(prev_end.year, prev_end.month, 1), prev_end
    if period == 'year':
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    return None, None


def _add_months(d, delta):
    month = d.month + delta
    year = d.year + (month - 1) // 12
    month = (month - 1) % 12 + 1
    return date(year, month, 1)


def _to_datetime(d):
    if d is None: return None
    if isinstance(d, datetime): return d
    if isinstance(d, date): return datetime.combine(d, datetime.min.time())
    return None


def _delta(current, previous):
    """Return {'pct', 'direction'} for display."""
    if previous is None:
        return {'pct': None, 'direction': 'neutral'}
    if previous == 0:
        if current == 0:
            return {'pct': 0.0, 'direction': 'flat'}
        return {'pct': 100.0, 'direction': 'up'}
    pct = (current - previous) / previous * 100
    if abs(pct) < 0.05:
        return {'pct': 0.0, 'direction': 'flat'}
    return {'pct': pct, 'direction': 'up' if pct > 0 else 'down'}


def _income_total_for(start, end):
    from app import db
    from app.models.wps.income import Income
    q = db.session.query(func.coalesce(func.sum(Income.total_amount), 0))
    if start: q = q.filter(Income.income_date >= start)
    if end:   q = q.filter(Income.income_date <= end)
    return float(q.scalar() or 0)

def _invoice_total_for(start, end):
    """
    Sum of Invoice.total_amount for invoices ISSUED in [start, end].
    This is the "billed" figure — includes paid + pending + overdue.
    Always >= the received figure from _income_total_for().
    """
    from app import db
    from app.models.finance.invoice import Invoice
    q = db.session.query(func.coalesce(func.sum(Invoice.total_amount), 0))
    if start:
        q = q.filter(Invoice.issue_date >= start)
    if end:
        q = q.filter(Invoice.issue_date <= end)
    return float(q.scalar() or 0)

def _expense_total_for(start, end, include_salaries=False):
    from app import db
    from app.models.wps.expense import Expense
    q = db.session.query(func.coalesce(
        func.sum(Expense.total_amount * func.coalesce(Expense.exchange_rate, 1)), 0
    ))
    if start: q = q.filter(Expense.expense_date >= start)
    if end:   q = q.filter(Expense.expense_date <= end)
    total = float(q.scalar() or 0)
    if include_salaries:
        total += _salary_total_for(start, end)
    return total


def _salary_total_for(start, end):
    from app import db
    from app.models.wps.salary import Salary
    q = db.session.query(func.coalesce(func.sum(Salary.net_salary), 0))
    if start:
        q = q.filter(Salary.year * 100 + Salary.month >= start.year * 100 + start.month)
    if end:
        q = q.filter(Salary.year * 100 + Salary.month <= end.year * 100 + end.month)
    return float(q.scalar() or 0)


def _get_monthly_chart_data(months=6):
    from app import db
    from app.models.wps.income import Income
    from app.models.wps.expense import Expense

    today = date.today()
    first_of_month = date(today.year, today.month, 1)
    result = []

    for i in range(months - 1, -1, -1):
        start = _add_months(first_of_month, -i)
        end_exclusive = _add_months(start, 1) - timedelta(days=1)

        income_val = float(db.session.query(
            func.coalesce(func.sum(Income.total_amount), 0)
        ).filter(
            Income.income_date >= start,
            Income.income_date <= end_exclusive,
        ).scalar() or 0)

        expense_val = float(db.session.query(
            func.coalesce(func.sum(Expense.total_amount * func.coalesce(Expense.exchange_rate, 1)), 0)
        ).filter(
            Expense.expense_date >= start,
            Expense.expense_date <= end_exclusive,
        ).scalar() or 0)

        salary_val = _salary_total_for(start, end_exclusive)

        result.append({
            'month': start.strftime('%b'),
            'year': start.year,
            'income': income_val,
            'expenses': expense_val + salary_val,
        })

    return result


def _get_expense_breakdown(start, end):
    from app import db
    from app.models.wps.expense import Expense

    breakdown = {}

    q = db.session.query(
        Expense.expense_type,
        func.sum(Expense.total_amount * func.coalesce(Expense.exchange_rate, 1)),
    ).group_by(Expense.expense_type)
    if start: q = q.filter(Expense.expense_date >= start)
    if end:   q = q.filter(Expense.expense_date <= end)

    for et, total in q.all():
        if et is None or total is None:
            continue
        key = _enum_value(et)
        label = str(key).replace('_', ' ').title()
        breakdown[label] = breakdown.get(label, 0) + float(total)

    salary_total = _salary_total_for(start, end)
    if salary_total > 0:
        breakdown['Salaries'] = breakdown.get('Salaries', 0) + salary_total

    return breakdown


def _get_top_outstanding(limit=5):
    from app import db
    from app.models.finance.invoice import Invoice
    from app.models.core.customer import Customer
    try:
        rows = db.session.query(
            Customer.company_name,
            func.sum(Invoice.total_amount - func.coalesce(Invoice.amount_paid, 0)).label('outstanding'),
        ).join(Invoice, Invoice.customer_id == Customer.id).filter(
            Invoice.status.in_(Invoice.OUTSTANDING_STATUSES)
        ).group_by(Customer.id, Customer.company_name).order_by(
            func.sum(Invoice.total_amount - func.coalesce(Invoice.amount_paid, 0)).desc()
        ).limit(limit).all()

        return [
            {'customer': r.company_name, 'outstanding': float(r.outstanding or 0)}
            for r in rows if (r.outstanding or 0) > 0
        ]
    except Exception as e:
        current_app.logger.warning("Top outstanding failed: %s", e)
        return []


def _get_needs_attention():
    from app import db
    items = []

    # Overdue invoices
    try:
        from app.models.finance.invoice import Invoice
        n = Invoice.query.filter(Invoice.status == 'overdue').count()
        if n > 0:
            items.append({
                'kind': 'danger',
                'icon': 'alert-circle',
                'label': f'{n} overdue invoice{"s" if n > 1 else ""}',
                'link': _safe_url('invoices.list_invoices', status='overdue'),
            })
    except Exception as e:
        current_app.logger.warning("Overdue invoices count failed: %s", e)

    # Pending salaries
    try:
        from app.models.wps.salary import Salary
        n = Salary.query.filter(Salary.status == 'pending').count()
        if n > 0:
            items.append({
                'kind': 'warning',
                'icon': 'wallet',
                'label': f'{n} pending salar{"ies" if n > 1 else "y"}',
                'link': _safe_url('salary.salaries'),
            })
    except Exception as e:
        current_app.logger.warning("Pending salaries count failed: %s", e)

    # Pending expenses requiring approval
    try:
        from app.models.wps.expense import Expense
        n = Expense.query.filter(
            Expense.status == 'pending',
            Expense.requires_approval == True,  # noqa: E712
        ).count()
        if n > 0:
            items.append({
                'kind': 'warning',
                'icon': 'receipt',
                'label': f'{n} expense{"s" if n > 1 else ""} awaiting approval',
                'link': _safe_url('expense.expenses'),
            })
    except Exception as e:
        current_app.logger.warning("Pending expenses count failed: %s", e)

    return items


def _get_notifications(limit=15):
    from app import db
    items = []

    # Overdue invoices
    try:
        from app.models.finance.invoice import Invoice
        for inv in Invoice.query.filter(Invoice.status == 'overdue').limit(limit).all():
            items.append({
                'kind': 'invoice',
                'title': 'Overdue invoice',
                'message': f'{getattr(inv, "invoice_number", "Invoice")} is overdue',
                'amount': float(getattr(inv, 'total_amount', 0) or 0),
                'link': _safe_url('invoices.list_invoices', status='overdue'),
                'icon': 'alert-circle',
                'severity': 'danger',
            })
    except Exception as e:
        current_app.logger.warning("Notifications: invoices failed: %s", e)

    # Pending salaries
    try:
        from app.models.wps.salary import Salary
        for s in Salary.query.filter(Salary.status == 'pending').limit(limit).all():
            items.append({
                'kind': 'salary',
                'title': 'Salary pending approval',
                'message': f'{s.salary_number} · {s.month}/{s.year}',
                'amount': float(s.net_salary or 0),
                'link': _safe_url('salary.salaries'),
                'icon': 'wallet',
                'severity': 'warning',
            })
    except Exception as e:
        current_app.logger.warning("Notifications: salaries failed: %s", e)

    # Pending expenses
    try:
        from app.models.wps.expense import Expense
        for e in Expense.query.filter(
            Expense.status == 'pending',
            Expense.requires_approval == True,  # noqa: E712
        ).limit(limit).all():
            items.append({
                'kind': 'expense',
                'title': 'Expense awaiting approval',
                'message': e.expense_number,
                'amount': float(e.total_amount or 0),
                'link': _safe_url('expense.expenses'),
                'icon': 'receipt',
                'severity': 'warning',
            })
    except Exception as e:
        current_app.logger.warning("Notifications: expenses failed: %s", e)

    return items[:limit]


def _get_recent_activities(limit=12):
    from app import db
    activities = []

    # Invoices
    try:
        from app.models.finance.invoice import Invoice
        for inv in Invoice.query.order_by(Invoice.id.desc()).limit(limit).all():
            raw_date = getattr(inv, 'invoice_date', None) or getattr(inv, 'created_at', None)
            dt = _to_datetime(raw_date)
            if dt is None: continue
            subject = None
            try:
                if getattr(inv, 'customer', None):
                    subject = inv.customer.company_name
            except Exception:
                pass
            status = str(_enum_value(inv.status or 'pending')).lower()
            activities.append({
                'type': 'invoice',
                'activity': 'Invoice created',
                'subject': subject,
                'reference': str(getattr(inv, 'invoice_number', None) or f'INV-{inv.id}'),
                'date': dt,
                'amount': float(getattr(inv, 'total_amount', None) or 0),
                'status': status,
                'icon': 'file-text',
                'link': _safe_url('invoices.list_invoices'),
            })
    except Exception as e:
        current_app.logger.warning("Recent invoices fetch failed: %s", e)

    # Incomes
    try:
        from app.models.wps.income import Income
        for inc in Income.query.order_by(Income.income_date.desc()).limit(limit).all():
            dt = _to_datetime(inc.income_date)
            if dt is None: continue
            subject = getattr(inc, 'customer_name', None)
            if not subject:
                try:
                    if getattr(inc, 'customer', None):
                        subject = inc.customer.company_name
                except Exception:
                    pass
            status = str(_enum_value(inc.status or 'pending')).lower()
            activities.append({
                'type': 'income',
                'activity': 'Payment received' if status == 'received' else 'Income recorded',
                'subject': subject,
                'reference': str(inc.income_number),
                'date': dt,
                'amount': float(inc.total_amount or 0),
                'status': status,
                'icon': 'trending-up',
                'link': _safe_url('income.incomes'),
            })
    except Exception as e:
        current_app.logger.warning("Recent incomes fetch failed: %s", e)

    # Expenses
    try:
        from app.models.wps.expense import Expense
        for exp in Expense.query.order_by(Expense.expense_date.desc()).limit(limit).all():
            dt = _to_datetime(exp.expense_date)
            if dt is None: continue
            subject = getattr(exp, 'vendor_name', None)
            if not subject:
                try:
                    if getattr(exp, 'employee', None):
                        subject = exp.employee.name
                except Exception:
                    pass
            status = str(_enum_value(exp.status or 'pending')).lower()
            activities.append({
                'type': 'expense',
                'activity': 'Expense recorded',
                'subject': subject,
                'reference': str(exp.expense_number),
                'date': dt,
                'amount': float(exp.total_amount or 0),
                'status': status,
                'icon': 'receipt',
                'link': _safe_url('expense.expenses'),
            })
    except Exception as e:
        current_app.logger.warning("Recent expenses fetch failed: %s", e)

    activities.sort(key=lambda a: a['date'], reverse=True)
    return activities[:limit]


# ──────────────────────────────────────────────────────────────
# Main dashboard
# ──────────────────────────────────────────────────────────────
@dashboard_bp.route('/dashboard')
@login_required
def dashboard():
    from app import db

    period = request.args.get('period', 'month')
    start_date, end_date = _period_range(period)
    prev_start, prev_end = _prev_period_range(period)

    delta_labels = {
        'today': 'vs yesterday',
        'month': 'vs last month',
        'year':  'vs last year',
    }
    delta_period_label = delta_labels.get(period, '')

    try:
        from app.models.finance.invoice import Invoice
        Invoice.sync_overdue_statuses()

        total_invoices = db.session.execute(text("SELECT COUNT(*) FROM invoice")).scalar() or 0
        pending_invoices = Invoice.query.filter(
            Invoice.status.in_(Invoice.OUTSTANDING_STATUSES)
        ).count()
        paid_invoices = db.session.execute(
            text("SELECT COUNT(*) FROM invoice WHERE status = 'paid'")
        ).scalar() or 0
        active_customers_count = db.session.execute(
            text("SELECT COUNT(*) FROM customer WHERE is_active = true")
        ).scalar() or 0
        outstanding_balance = float(Invoice.get_total_outstanding() or 0)

        total_income_received = float(db.session.query(
            func.coalesce(func.sum(Invoice.amount_paid), 0)
        ).scalar() or 0)

                # ── Income: received vs billed ─────────────────────────
        # Received Income  = actual cash collected (from Income table;
        #                    rows exist only when a payment completes).
        # Total Income     = everything billed to customers (from Invoice
        #                    table; includes paid + pending + overdue).
        #
        # The dashboard now shows BOTH. Total Income will always be
        # greater than or equal to Received Income. The difference is
        # "outstanding income" — money earned but not yet collected.
        received_income = _income_total_for(start_date, end_date)
        prev_received = _income_total_for(prev_start, prev_end)
        income_delta = {**_delta(received_income, prev_received), 'good': 'up'}

        total_income_billed = _invoice_total_for(start_date, end_date)
        prev_total_billed = _invoice_total_for(prev_start, prev_end)
        total_income_billed_delta = {
            **_delta(total_income_billed, prev_total_billed),
            'good': 'up',
        }

        outstanding_income = max(total_income_billed - received_income, 0)

        # Keep `total_income` pointing at received_income so all
        # existing callers (net_profit, financial_summary, etc.)
        # keep working with the same numeric semantics as before.
        total_income = received_income

        # Expenses (incl. salaries, period + prev)
        expense_only_total = _expense_total_for(start_date, end_date, include_salaries=False)
        total_salaries = _salary_total_for(start_date, end_date)
        total_expenses = expense_only_total + total_salaries

        prev_expenses = _expense_total_for(prev_start, prev_end, include_salaries=True)
        expenses_delta = {**_delta(total_expenses, prev_expenses), 'good': 'down'}

        # Profit
        net_profit = total_income - total_expenses
        profit_margin = (net_profit / total_income * 100) if total_income > 0 else 0

        # Employees
        try:
            from app.models.wps.employee import Employee
            total_employees = Employee.query.count()
            try:
                active_employees = Employee.query.filter_by(is_active=True).count()
            except Exception:
                try:
                    active_employees = Employee.query.filter(Employee.status == 'active').count()
                except Exception:
                    active_employees = total_employees
        except Exception:
            total_employees = 0
            active_employees = 0

        # Chart data
        chart_data = _get_monthly_chart_data(months=6)
        expense_breakdown = _get_expense_breakdown(start_date, end_date)

        # Insights
        recent_activities = _get_recent_activities(limit=10)
        needs_attention = _get_needs_attention()
        top_outstanding = _get_top_outstanding(limit=5)

        financial_summary = {
            'total_income': total_income,
            'income_from_invoices': total_income_received,
            'expense_only': expense_only_total,
            'total_salaries': total_salaries,
            'total_expenses': total_expenses,
            'net_profit': net_profit,
            'profit_margin': profit_margin,
        }

        try:
            from app.models.wps.shipment import Shipment
            logistics_data = {
                'total_shipments': Shipment.query.count(),
                'pending_shipments': Shipment.query.filter_by(status='pending').count(),
                'delivered_shipments': Shipment.query.filter_by(status='delivered').count(),
            }
        except Exception:
            logistics_data = {'total_shipments': 0, 'pending_shipments': 0, 'delivered_shipments': 0}

        return render_template(
            'accounts/dashboard.html',
            # legacy / existing variables
            total_invoices=total_invoices,
            pending_invoices=pending_invoices,
            paid_invoices=paid_invoices,
            active_customers_count=active_customers_count,
            outstanding_balance=outstanding_balance,
            total_income_received=total_income_received,
            total_expenses=total_expenses,
            financial_summary=financial_summary,
            logistics_data=logistics_data,
            # new variables
            total_income=total_income,
            received_income=received_income,
            total_income_billed=total_income_billed,
            total_income_billed_delta=total_income_billed_delta,
            outstanding_income=outstanding_income,
            expense_only_total=expense_only_total,
            total_salaries=total_salaries,
            net_profit=net_profit,
            profit_margin=profit_margin,
            total_employees=total_employees,
            active_employees=active_employees,
            recent_activities=recent_activities,
            period=period,
            delta_period_label=delta_period_label,
            income_delta=income_delta,
            expenses_delta=expenses_delta,
            chart_data=chart_data,
            expense_breakdown=expense_breakdown,
            needs_attention=needs_attention,
            top_outstanding=top_outstanding,
            error=None,
            now=datetime.now(),
        )
    except Exception as e:
        current_app.logger.exception("Dashboard error: %s", e)
        return render_template(
            'accounts/dashboard.html',
            total_invoices=0, pending_invoices=0, paid_invoices=0,
            active_customers_count=0, outstanding_balance=0,
            total_income_received=0, total_expenses=0,
            financial_summary={}, logistics_data={},
            total_income=0, expense_only_total=0, total_salaries=0,received_income=0,
            total_income_billed=0,
            total_income_billed_delta={'pct': None, 'direction': 'neutral', 'good': 'up'},
            outstanding_income=0,
            net_profit=0, profit_margin=0,
            total_employees=0, active_employees=0,
            recent_activities=[], period=period,
            delta_period_label=delta_period_label,
            income_delta={'pct': None, 'direction': 'neutral', 'good': 'up'},
            expenses_delta={'pct': None, 'direction': 'neutral', 'good': 'down'},
            chart_data=[], expense_breakdown={},
            needs_attention=[], top_outstanding=[],
            error=str(e), now=datetime.now(),
        )


# ──────────────────────────────────────────────────────────────
# Search
# ──────────────────────────────────────────────────────────────
@dashboard_bp.route('/dashboard/search')
@login_required
def search():
    from app import db
    q = (request.args.get('q') or '').strip()
    results = {'invoices': [], 'customers': [], 'employees': [], 'incomes': [], 'expenses': []}
    total = 0

    if q and len(q) >= 2:
        like = f'%{q}%'

        try:
            from app.models.finance.invoice import Invoice
            results['invoices'] = Invoice.query.filter(
                Invoice.invoice_number.ilike(like)
            ).order_by(Invoice.id.desc()).limit(10).all()
            total += len(results['invoices'])
        except Exception as e:
            current_app.logger.warning("Search invoices failed: %s", e)

        try:
            from app.models.core.customer import Customer
            results['customers'] = Customer.query.filter(
                Customer.company_name.ilike(like)
            ).limit(10).all()
            total += len(results['customers'])
        except Exception as e:
            current_app.logger.warning("Search customers failed: %s", e)

        try:
            from app.models.wps.employee import Employee
            results['employees'] = Employee.query.filter(
                Employee.name.ilike(like)
            ).limit(10).all()
            total += len(results['employees'])
        except Exception as e:
            current_app.logger.warning("Search employees failed: %s", e)

        try:
            from app.models.wps.income import Income
            results['incomes'] = Income.query.filter(
                Income.income_number.ilike(like)
            ).order_by(Income.income_date.desc()).limit(10).all()
            total += len(results['incomes'])
        except Exception as e:
            current_app.logger.warning("Search incomes failed: %s", e)

        try:
            from app.models.wps.expense import Expense
            results['expenses'] = Expense.query.filter(
                Expense.expense_number.ilike(like)
            ).order_by(Expense.expense_date.desc()).limit(10).all()
            total += len(results['expenses'])
        except Exception as e:
            current_app.logger.warning("Search expenses failed: %s", e)

    return render_template(
        'accounts/dashboard_search.html',
        q=q, results=results, total=total,
        now=datetime.now(),
    )


# ──────────────────────────────────────────────────────────────
# Notifications API (JSON)
# ──────────────────────────────────────────────────────────────
@dashboard_bp.route('/dashboard/notifications')
@login_required
def notifications_api():
    try:
        items = _get_notifications(limit=15)
        return jsonify({'success': True, 'items': items, 'count': len(items)})
    except Exception as e:
        current_app.logger.exception("Notifications API failed: %s", e)
        return jsonify({'success': False, 'items': [], 'count': 0}), 500


# ──────────────────────────────────────────────────────────────
# Sub-pages (unchanged)
# ──────────────────────────────────────────────────────────────
@dashboard_bp.route('/dashboard/income')
@login_required
def income_details():
    from app import db
    from app.models.core.customer import Customer
    from app.models.finance.invoice import Invoice

    customer_totals = db.session.query(
        Customer.company_name,
        func.sum(Invoice.amount_paid).label('total_paid'),
        func.count(Invoice.id).label('invoice_count'),
    ).join(Invoice, Invoice.customer_id == Customer.id).filter(
        Invoice.amount_paid > 0
    ).group_by(Customer.id, Customer.company_name).order_by(
        func.sum(Invoice.amount_paid).desc()
    ).all()

    total_received = sum(float(row.total_paid or 0) for row in customer_totals)
    return render_template(
        'accounts/dashboard_income.html',
        customer_totals=customer_totals,
        total_received=total_received,
        now=datetime.now(),
    )


@dashboard_bp.route('/dashboard/expenses')
@login_required
def expense_details():
    from app import db
    from app.models.wps.expense import Expense

    expenses = Expense.query.order_by(
        Expense.expense_date.desc(), Expense.created_at.desc()
    ).all()
    total_expenses = sum(
        float((expense.total_amount or 0) * (expense.exchange_rate or 1))
        for expense in expenses
    )
    return render_template(
        'accounts/dashboard_expenses.html',
        expenses=expenses,
        total_expenses=total_expenses,
        now=datetime.now(),
    )


@dashboard_bp.route('/dashboard/salaries')
@login_required
def salaries_overview():
    from app.models.wps.salary import Salary

    period = request.args.get('period', 'month')
    query = Salary.query
    if period in ('today', 'month'):
        today = date.today()
        query = query.filter(Salary.year == today.year, Salary.month == today.month)
    elif period == 'year':
        query = query.filter(Salary.year == date.today().year)

    salaries = query.order_by(
        Salary.year.desc(), Salary.month.desc(), Salary.id.desc()
    ).all()

    totals = {
        'count': len(salaries),
        'gross_salary': float(sum((s.gross_salary or 0) for s in salaries)),
        'net_salary': float(sum((s.net_salary or 0) for s in salaries)),
        'deductions': float(sum((s.total_deductions or 0) for s in salaries)),
    }

    return render_template(
        'accounts/dashboard_salaries.html',
        salaries=salaries, totals=totals, period=period, now=datetime.now(),
    )


@dashboard_bp.route('/dashboard/profit-loss')
@login_required
def profit_loss():
    period = request.args.get('period', 'year')
    start_date, end_date = _period_range(period)

    income_total = _income_total_for(start_date, end_date)
    expense_only_total = _expense_total_for(start_date, end_date, include_salaries=False)
    salary_total = _salary_total_for(start_date, end_date)
    total_expenses = expense_only_total + salary_total
    profit = income_total - total_expenses
    profit_margin = (profit / income_total * 100) if income_total > 0 else 0

    return render_template(
        'accounts/dashboard_profit_loss.html',
        income_total=income_total,
        expense_only_total=expense_only_total,
        salary_total=salary_total,
        total_expenses=total_expenses,
        profit=profit,
        profit_margin=profit_margin,
        period=period,
        now=datetime.now(),
    )