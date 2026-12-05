from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, JSON, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

def utcnow(): return datetime.now(timezone.utc)
class Base(DeclarativeBase): pass
class User(Base):
    __tablename__='users'
    id: Mapped[object]=mapped_column(UUID(as_uuid=True),primary_key=True,default=uuid4)
    display_name: Mapped[str]=mapped_column(String(160),default='')
    stream: Mapped[str]=mapped_column(String(80),default='',nullable=False)
    subject: Mapped[str]=mapped_column(String(120),default='',nullable=False)
    email: Mapped[str|None]=mapped_column(String(320),unique=True,nullable=True)
    role: Mapped[str]=mapped_column(String(20),default='student',nullable=False)
    status: Mapped[str]=mapped_column(String(20),default='pending',nullable=False)
    is_banned: Mapped[bool]=mapped_column(Boolean,default=False,nullable=False)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    updated_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow,onupdate=utcnow)
    identities: Mapped[list['UserIdentity']]=relationship(back_populates='user',cascade='all, delete-orphan')
class UserIdentity(Base):
    __tablename__='user_identities'
    __table_args__=(UniqueConstraint('provider','provider_subject',name='uq_identity_provider_subject'),UniqueConstraint('provider','user_id',name='uq_identity_provider_user'))
    id: Mapped[object]=mapped_column(UUID(as_uuid=True),primary_key=True,default=uuid4)
    user_id: Mapped[object]=mapped_column(UUID(as_uuid=True),ForeignKey('users.id',ondelete='CASCADE'),nullable=False)
    provider: Mapped[str]=mapped_column(String(24),nullable=False)
    provider_subject: Mapped[str]=mapped_column(String(160),nullable=False)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    user: Mapped[User]=relationship(back_populates='identities')
class DomainRecord(Base):
    __tablename__='domain_records'
    __table_args__=(Index('ix_domain_kind_created','kind','created_at'),Index('ix_domain_owner_kind','owner_user_id','kind'),Index('ix_domain_external_id','kind','external_id',unique=True))
    id: Mapped[object]=mapped_column(UUID(as_uuid=True),primary_key=True,default=uuid4)
    kind: Mapped[str]=mapped_column(String(40),nullable=False)
    owner_user_id: Mapped[object|None]=mapped_column(UUID(as_uuid=True),ForeignKey('users.id',ondelete='SET NULL'),nullable=True)
    external_id: Mapped[str|None]=mapped_column(String(180),nullable=True)
    payload: Mapped[dict]=mapped_column(JSON().with_variant(JSONB,'postgresql'),nullable=False,default=dict)
    is_deleted: Mapped[bool]=mapped_column(Boolean,default=False,nullable=False)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    updated_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow,onupdate=utcnow)
class OutboxEvent(Base):
    __tablename__='outbox_events'
    __table_args__=(Index('ix_outbox_pending','processed_at','created_at'),)
    id: Mapped[object]=mapped_column(UUID(as_uuid=True),primary_key=True,default=uuid4)
    event_type: Mapped[str]=mapped_column(String(100),nullable=False)
    aggregate_type: Mapped[str]=mapped_column(String(80),nullable=False)
    aggregate_id: Mapped[str]=mapped_column(String(160),nullable=False)
    payload: Mapped[dict]=mapped_column(JSON,nullable=False)
    attempts: Mapped[int]=mapped_column(default=0,nullable=False)
    last_error: Mapped[str|None]=mapped_column(Text,nullable=True)
    next_attempt_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    processed_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    dead_lettered_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)


class TelegramLinkChallenge(Base):
    __tablename__='telegram_link_challenges'
    __table_args__=(Index('ix_telegram_link_challenge_expiry','expires_at','consumed_at'),)
    id: Mapped[object]=mapped_column(UUID(as_uuid=True),primary_key=True,default=uuid4)
    user_id: Mapped[object]=mapped_column(UUID(as_uuid=True),ForeignKey('users.id',ondelete='CASCADE'),nullable=False)
    code_hash: Mapped[str]=mapped_column(String(64),unique=True,nullable=False)
    expires_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),nullable=False)
    consumed_at: Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    created_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
