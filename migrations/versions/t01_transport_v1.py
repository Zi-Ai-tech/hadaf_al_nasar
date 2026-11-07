"""Add transport operations fields to Shipment

Revision ID: t01_transport_v1
Revises: c71c3f13dfa5
Create Date: 2026-11-01

"""
from alembic import op
import sqlalchemy as sa

revision = 't01_transport_v1'
down_revision = 'c71c3f13dfa5'  # Points to your current database head
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('shipment', schema=None) as batch_op:
        batch_op.add_column(sa.Column('project_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('assigned_vehicle_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('created_by', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('origin_location', sa.String(length=200), nullable=True))
        batch_op.add_column(sa.Column('destination_location', sa.String(length=200), nullable=True))
        batch_op.add_column(sa.Column('weight_kg', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('volume_m3', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('estimated_delivery_date', sa.Date(), nullable=True))
        batch_op.add_column(sa.Column('delivered_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('cancellation_reason', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('internal_notes', sa.Text(), nullable=True))

        batch_op.create_foreign_key(
            'fk_shipment_project_id', 'project',
            ['project_id'], ['id'], ondelete='SET NULL',
        )
        batch_op.create_foreign_key(
            'fk_shipment_assigned_vehicle_id', 'vehicle',
            ['assigned_vehicle_id'], ['id'], ondelete='SET NULL',
        )
        batch_op.create_foreign_key(
            'fk_shipment_created_by', 'users',
            ['created_by'], ['id'], ondelete='SET NULL',
        )


def downgrade():
    with op.batch_alter_table('shipment', schema=None) as batch_op:
        batch_op.drop_constraint('fk_shipment_created_by', type_='foreignkey')
        batch_op.drop_constraint('fk_shipment_assigned_vehicle_id', type_='foreignkey')
        batch_op.drop_constraint('fk_shipment_project_id', type_='foreignkey')
        batch_op.drop_column('internal_notes')
        batch_op.drop_column('cancellation_reason')
        batch_op.drop_column('delivered_at')
        batch_op.drop_column('estimated_delivery_date')
        batch_op.drop_column('volume_m3')
        batch_op.drop_column('weight_kg')
        batch_op.drop_column('destination_location')
        batch_op.drop_column('origin_location')
        batch_op.drop_column('created_by')
        batch_op.drop_column('assigned_vehicle_id')
        batch_op.drop_column('project_id')