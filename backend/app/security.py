from dataclasses import dataclass
import asyncio
from fastapi import Depends,HTTPException
from fastapi.security import HTTPAuthorizationCredentials,HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from firebase_admin import auth as firebase_auth
from .config import get_settings
from .database import get_db
from .models import User,UserIdentity,OutboxEvent
bearer=HTTPBearer(auto_error=False)
@dataclass(frozen=True)
class Principal:
    firebase_uid:str
    email:str|None
    user_id:object
    role:str
    status:str
    claims:dict

def initialize_firebase():
    import json, firebase_admin
    from firebase_admin import credentials
    s=get_settings()
    if firebase_admin._apps: return True
    if not s.firebase_service_account_json.strip(): return False
    try:
        cred=credentials.Certificate(json.loads(s.firebase_service_account_json))
        opts={'projectId':s.firebase_project_id} if s.firebase_project_id else None
        firebase_admin.initialize_app(cred,opts)
        return True
    except Exception: return False

async def require_principal(credentials:HTTPAuthorizationCredentials|None=Depends(bearer),db:AsyncSession=Depends(get_db)):
    if credentials is None or credentials.scheme.lower()!='bearer': raise HTTPException(401,'Authentication required')
    if not initialize_firebase(): raise HTTPException(503,'Identity provider is not configured')
    try: decoded=await asyncio.to_thread(firebase_auth.verify_id_token,credentials.credentials,check_revoked=True)
    except Exception: raise HTTPException(401,'Invalid or expired identity token') from None
    uid=decoded.get('uid')
    if not isinstance(uid,str) or not uid: raise HTTPException(401,'Invalid identity token')
    identity=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='firebase',UserIdentity.provider_subject==uid))
    user=await db.get(User,identity.user_id) if identity else None
    if user is None:
        # Link to an existing account only when Firebase explicitly marks the
        # email as verified. Never accept an email supplied by the app body.
        raw_email=decoded.get('email') if isinstance(decoded.get('email'),str) else None
        verified_email=raw_email if decoded.get('email_verified') is True else None
        if verified_email:
            user=await db.scalar(select(User).where(User.email==verified_email))
        admin=uid in get_settings().admin_uid_list
        if user is None:
            # Neon is the sole source of truth. A first Firebase sign-in
            # provisions a pending student unless the UID is explicitly
            # allow-listed as an administrator.
            user=User(
                email=raw_email,
                display_name=str(decoded.get('name') or '')[:160],
                stream='', subject='',
                role='admin' if admin else 'student',
                status='active' if admin else 'pending',
            )
            db.add(user); await db.flush()
        db.add(UserIdentity(user_id=user.id,provider='firebase',provider_subject=uid))
        if uid in get_settings().admin_uid_list:
            user.role='admin'; user.status='active'
        profile_status='ok' if user.status=='active' else user.status
        profile_data={
            'uid':uid,'email':user.email or '', 'realName':user.display_name,
            'role':user.role,'stream':user.stream,'subject':user.subject,
            'status':profile_status,
        }
        db.add(OutboxEvent(
            event_type='user.provisioned', aggregate_type='user', aggregate_id=str(user.id),
            payload={'collection':'users','document_id':uid,'data':profile_data},
        ))
        await db.commit()
    effective_status='banned' if user.is_banned else user.status
    return Principal(uid,user.email,user.id,user.role,effective_status,decoded)
async def require_active_principal(p:Principal=Depends(require_principal)):
    if p.status != 'active':
        raise HTTPException(403,'Account approval is pending')
    return p

def require_roles(*roles):
    async def check(p:Principal=Depends(require_active_principal)):
        if p.role not in roles: raise HTTPException(403,'Insufficient permissions')
        return p
    return check
