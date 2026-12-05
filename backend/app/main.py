from contextlib import asynccontextmanager
import asyncio
from datetime import datetime,timezone,timedelta
import hashlib,secrets,json
from typing import Any
from uuid import UUID
from fastapi import FastAPI,Depends,HTTPException,Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy import select,func,text,or_,cast
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from .config import get_settings
from .database import engine,get_db
from .models import User,UserIdentity,DomainRecord,OutboxEvent,TelegramLinkChallenge
from .security import Principal,initialize_firebase,require_principal,require_active_principal,require_roles
KINDS={'grades','announcements','teachers','streams','classFiles','fileNotifications','chats','messages','subjects','config'}
STAFF_WRITE={'grades','announcements','teachers','streams','classFiles','subjects','config'}
PRIVATE={'fileNotifications','chats','messages'}
class RecordCreate(BaseModel):
    model_config=ConfigDict(extra='forbid')
    payload:dict[str,Any]=Field(default_factory=dict)
    external_id:str|None=Field(default=None,max_length=180)
class RecordPatch(BaseModel):
    model_config=ConfigDict(extra='forbid')
    payload:dict[str,Any]|None=None
    is_deleted:bool|None=None
class UserRoleUpdate(BaseModel):
    role:str=Field(pattern='^(admin|teacher|student)$')
    status:str=Field(default='active',pattern='^(pending|active|disabled|rejected|banned)$')
    stream:str|None=Field(default=None,max_length=80)
    subject:str|None=Field(default=None,max_length=120)
class UserProfileUpdate(BaseModel):
    display_name:str|None=Field(default=None,max_length=160)
    stream:str|None=Field(default=None,max_length=80)
    subject:str|None=Field(default=None,max_length=120)
class ChatMessageCreate(BaseModel):
    text:str=Field(min_length=1,max_length=5000)
class TelegramSessionLinkRequest(BaseModel):
    telegram_session_token:str=Field(min_length=32,max_length=256)
@asynccontextmanager
async def lifespan(app):
    initialize_firebase(); yield; await engine.dispose()
s=get_settings(); app=FastAPI(title='KISM Central API',version='1.1.0',lifespan=lifespan)
if s.cors_origin_list: app.add_middleware(CORSMiddleware,allow_origins=s.cors_origin_list,allow_credentials=True,allow_methods=['GET','POST','PATCH'],allow_headers=['Authorization','Content-Type','Idempotency-Key'])
def serialize(x): return {'id':str(x.id),'kind':x.kind,'owner_user_id':str(x.owner_user_id) if x.owner_user_id else None,'external_id':x.external_id,'payload':x.payload,'created_at':x.created_at.isoformat(),'updated_at':x.updated_at.isoformat()}
def staff_owns_payload(kind:str,p:Principal,payload:dict[str,Any])->bool:
    field={'grades':'teacherUid','announcements':'authorUid','teachers':'firebaseUid','classFiles':'uploaderUid'}.get(kind)
    if field is None: return False
    return payload.get(field)==p.firebase_uid

async def telegram_id_for_firebase(db:AsyncSession,firebase_uid:str|None):
    if not firebase_uid: return None
    user_id=await db.scalar(select(UserIdentity.user_id).where(UserIdentity.provider=='firebase',UserIdentity.provider_subject==firebase_uid))
    if user_id is None: return None
    value=await db.scalar(select(UserIdentity.provider_subject).where(UserIdentity.provider=='telegram',UserIdentity.user_id==user_id))
    return int(value) if value and str(value).isdigit() else None
@app.get('/health/live')
async def live(): return {'status':'ok','service':'kism-central-api'}
@app.get('/health/ready')
async def ready(db:AsyncSession=Depends(get_db)):
    required_tables=('users','user_identities','domain_records','outbox_events','bot_users','channels','files','grades','announcements','auth_sessions','telegram_link_challenges')
    try:
        await db.execute(text('SELECT 1'))
        for table in required_tables:
            exists=await db.scalar(text('SELECT to_regclass(:name)'),{'name':f'public.{table}'})
            if exists is None: raise HTTPException(503,f'Database migration missing: {table}')
    except HTTPException:
        raise
    except Exception: raise HTTPException(503,'Database unavailable') from None
    if not initialize_firebase(): raise HTTPException(503,'Firebase Authentication is not configured')
    return {'status':'ready','database':'ok','firebase_auth':True,'migrations':'ok'}
@app.get('/v1/me')
async def me(p:Principal=Depends(require_principal),db:AsyncSession=Depends(get_db)):
    user=await db.get(User,p.user_id)
    telegram_id=await db.scalar(select(UserIdentity.provider_subject).where(UserIdentity.user_id==p.user_id,UserIdentity.provider=='telegram'))
    return {'id':str(p.user_id),'firebase_uid':p.firebase_uid,'email':p.email,'role':p.role,'status':p.status,'display_name':user.display_name if user else '', 'stream':user.stream if user else '', 'subject':user.subject if user else '', 'telegram_id':int(telegram_id) if telegram_id and str(telegram_id).isdigit() else None}
@app.get('/v1/records/{kind}')
async def list_records(kind:str,limit:int=Query(50,ge=1,le=100),offset:int=Query(0,ge=0),db:AsyncSession=Depends(get_db),p:Principal=Depends(require_active_principal)):
    if kind not in KINDS: raise HTTPException(404,'Unknown resource')
    q=select(DomainRecord).where(DomainRecord.kind==kind,DomainRecord.is_deleted.is_(False))
    if kind in PRIVATE and p.role!='admin':
        if kind=='fileNotifications':
            q=q.where(DomainRecord.owner_user_id==p.user_id)
        else:
            q=q.where(or_(DomainRecord.owner_user_id==p.user_id,cast(DomainRecord.payload,JSONB).contains({'participantUids':[p.firebase_uid]})))
    if kind=='grades' and p.role!='admin':
        field='studentUid' if p.role=='student' else 'teacherUid'
        q=q.where(DomainRecord.payload[field].as_string()==p.firebase_uid)
    if kind=='classFiles' and p.role!='admin':
        q=q.where(or_(func.coalesce(DomainRecord.payload['category'].as_string(),'shared')!='private',DomainRecord.owner_user_id==p.user_id))
    if kind=='announcements':
        if p.role=='teacher':
            q=q.where(DomainRecord.payload['authorUid'].as_string()==p.firebase_uid)
        elif p.role=='student':
            user=await db.get(User,p.user_id); stream=user.stream if user else ''
            q=q.where(or_(func.coalesce(DomainRecord.payload['target'].as_string(),'all')=='all',DomainRecord.payload['stream'].as_string()==stream,cast(DomainRecord.payload,JSONB)['targetIds'].contains([p.firebase_uid])))
    total=await db.scalar(select(func.count()).select_from(q.subquery()))
    rows=(await db.scalars(q.order_by(DomainRecord.created_at.desc()).offset(offset).limit(min(limit,s.max_page_size)))).all()
    return {'items':[serialize(x) for x in rows],'total':total or 0,'limit':limit,'offset':offset}
@app.post('/v1/records/{kind}',status_code=201)
async def create_record(kind:str,b:RecordCreate,db:AsyncSession=Depends(get_db),p:Principal=Depends(require_active_principal)):
    if kind not in KINDS: raise HTTPException(404,'Unknown resource')
    if kind=='messages': raise HTTPException(405,'Use the chat message endpoint')
    if kind in STAFF_WRITE and p.role!='admin':
        owns=staff_owns_payload(kind,p,b.payload)
        if kind=='classFiles' and owns:
            pass
        elif p.role=='teacher' and owns and kind in {'grades','announcements','teachers'}:
            pass
        else:
            raise HTTPException(403,'Insufficient permission for this resource')
    if kind=='fileNotifications' and b.payload.get('fromUid')!=p.firebase_uid:
        raise HTTPException(403,'Notification owner must match the signed-in user')
    payload=dict(b.payload)
    if kind=='fileNotifications':
        if payload.get('type') not in {'request','report'} or not str(payload.get('message','')).strip():
            raise HTTPException(400,'Invalid file notification')
        current_user=await db.get(User,p.user_id)
        payload['fromName']=current_user.display_name if current_user else ''
    if kind=='grades':
        student_uid=payload.get('studentUid')
        teacher_uid=payload.get('teacherUid')
        if not isinstance(student_uid,str) or not isinstance(teacher_uid,str):
            raise HTTPException(400,'Student and teacher accounts are required')
        student_identity=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='firebase',UserIdentity.provider_subject==student_uid))
        teacher_identity=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='firebase',UserIdentity.provider_subject==teacher_uid))
        if student_identity is None or teacher_identity is None: raise HTTPException(404,'Student or teacher account not found')
        student_user=await db.get(User,student_identity.user_id)
        teacher_user=await db.get(User,teacher_identity.user_id)
        if student_user is None or student_user.status!='active' or student_user.role!='student':
            raise HTTPException(403,'Student account is not active')
        if teacher_user is None or teacher_user.status!='active' or teacher_user.role not in {'teacher','admin'}:
            raise HTTPException(403,'Teacher account is not active')
        payload['studentName']=student_user.display_name
        payload['teacherName']=teacher_user.display_name
        if not str(payload.get('subject','')).strip() or not str(payload.get('examTitle','')).strip():
            raise HTTPException(400,'Grade subject and exam title are required')
        try:
            score=float(payload.get('score',-1)); max_score=float(payload.get('maxScore',20))
        except (TypeError,ValueError):
            raise HTTPException(400,'Invalid grade score') from None
        if max_score<=0 or score<0 or score>max_score:
            raise HTTPException(400,'Grade score is outside the allowed range')
        payload['score']=score; payload['maxScore']=max_score
        student_tg=await telegram_id_for_firebase(db,student_uid)
        teacher_tg=await telegram_id_for_firebase(db,teacher_uid)
        correction_file=''
        correction_id=payload.get('correctionBotFileId')
        if correction_id is not None:
            try: correction_id=int(correction_id)
            except (TypeError,ValueError): raise HTTPException(400,'Invalid correction file reference') from None
            correction_file=await db.scalar(text('SELECT file_id FROM files WHERE id=:id'),{'id':correction_id}) or ''
            if not correction_file: raise HTTPException(404,'Correction file not found')
            payload['correctionBotFileId']=correction_id
        if student_tg and teacher_tg:
            result=await db.execute(text("INSERT INTO grades(student_id,teacher_id,subject,exam_title,score,max_score,correction_file_id,correction_title) VALUES(:student,:teacher,:subject,:title,:score,:max_score,:correction,:correction_title) RETURNING id"),{
                'student':student_tg,'teacher':teacher_tg,'subject':str(payload.get('subject','')),'title':str(payload.get('examTitle','')),
                'score':score,'max_score':max_score,
                'correction':correction_file,'correction_title':str(payload.get('correctionFileName','')),
            })
            payload['botRowId']=result.scalar_one()
    if kind=='announcements':
        if not str(payload.get('title','')).strip() or not str(payload.get('body','')).strip():
            raise HTTPException(400,'Announcement title and body are required')
        if payload.get('target','all')!='all' and not str(payload.get('stream','')).strip():
            raise HTTPException(400,'A target stream is required')
        author_identity=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='firebase',UserIdentity.provider_subject==payload.get('authorUid')))
        author_user=await db.get(User,author_identity.user_id) if author_identity else None
        if author_user is None or author_user.status!='active' or author_user.role not in {'teacher','admin'}:
            raise HTTPException(403,'Announcement author must be an active teacher or administrator')
        payload['authorName']=author_user.display_name
    if kind=='announcements':
        author_tg=await telegram_id_for_firebase(db,payload.get('authorUid'))
        if author_tg:
            target_uids=payload.get('targetIds',[])
            target_tg=[]
            if isinstance(target_uids,list):
                for target_uid in target_uids:
                    telegram_id=await telegram_id_for_firebase(db,str(target_uid))
                    if telegram_id: target_tg.append(telegram_id)
            target_type='all' if payload.get('target','all')=='all' else 'selected'
            result=await db.execute(text("INSERT INTO announcements(teacher_id,title,body,target_type,target_ids) VALUES(:teacher,:title,:body,:target_type,:target_ids) RETURNING id"),{
                'teacher':author_tg,'title':str(payload.get('title','')),'body':str(payload.get('body','')),
                'target_type':target_type,'target_ids':json.dumps(target_tg),
            })
            payload['botRowId']=result.scalar_one()
    if kind=='classFiles' and payload.get('botFileId') is not None:
        try: bot_file_id=int(payload.get('botFileId'))
        except (TypeError,ValueError): raise HTTPException(400,'Invalid bot file reference') from None
        file_result=await db.execute(text('SELECT id,uploader_id,firebase_uid,category FROM files WHERE id=:id'),{'id':bot_file_id})
        file_row=file_result.mappings().first()
        if file_row is None: raise HTTPException(404,'Bot file not found')
        if p.role!='admin':
            own_telegram_id=await telegram_id_for_firebase(db,p.firebase_uid)
            owns_file=file_row['firebase_uid']==p.firebase_uid or (own_telegram_id is not None and file_row['uploader_id']==own_telegram_id)
            if not owns_file: raise HTTPException(403,'You can only attach files that you uploaded')
        payload['botRowId']=bot_file_id
    if kind=='teachers' and (not str(payload.get('name','')).strip() or not str(payload.get('subject','')).strip()):
        raise HTTPException(400,'Teacher name and subject are required')
    if kind=='classFiles' and (not str(payload.get('title','')).strip() or not str(payload.get('subject','')).strip()):
        raise HTTPException(400,'File title and subject are required')
    if kind=='classFiles' and payload.get('botFileId') is None:
        raise HTTPException(400,'A Telegram storage file reference is required')
    if kind=='classFiles':
        current_user=await db.get(User,p.user_id)
        payload['uploaderName']=current_user.display_name if current_user else ''
    if kind=='streams' and not str(payload.get('name','')).strip():
        raise HTTPException(400,'Stream name is required')
    if kind=='chats' and not b.external_id:
        raise HTTPException(400,'A stable chat ID is required')
    if kind=='teachers' and payload.get('firebaseUid'):
        teacher_uid=payload.get('firebaseUid')
        teacher=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='firebase',UserIdentity.provider_subject==teacher_uid)) if isinstance(teacher_uid,str) else None
        if teacher is None: raise HTTPException(404,'Teacher account not found')
        teacher_user=await db.get(User,teacher.user_id)
        if teacher_user is None or teacher_user.status!='active' or teacher_user.role not in {'teacher','admin'}:
            raise HTTPException(403,'Teacher directory entry must belong to an active teacher')
        if p.role=='teacher' and teacher_uid==p.firebase_uid:
            payload['name']=teacher_user.display_name
    if kind=='teachers' and p.role=='teacher' and payload.get('telegramId') is not None:
        linked_telegram=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='telegram',UserIdentity.provider_subject==str(payload['telegramId']),UserIdentity.user_id==p.user_id))
        if linked_telegram is None: raise HTTPException(403,'Telegram ID must belong to the signed-in teacher')
    if kind=='config' and b.external_id=='channels':
        await db.execute(text("INSERT INTO channels(key,title,invite_link) VALUES('public_class',:title,:invite) ON CONFLICT(key) DO UPDATE SET title=EXCLUDED.title,invite_link=EXCLUDED.invite_link"),{'title':str(payload.get('publicTitle','')),'invite':str(payload.get('publicInvite',''))})
        await db.execute(text("INSERT INTO channels(key,title,invite_link) VALUES('teachers_only',:title,:invite) ON CONFLICT(key) DO UPDATE SET title=EXCLUDED.title,invite_link=EXCLUDED.invite_link"),{'title':str(payload.get('teachersTitle','')),'invite':str(payload.get('teachersInvite',''))})
    if kind in {'chats','messages'}:
        participants=b.payload.get('participantUids',[])
        if not isinstance(participants,list) or not all(isinstance(x,str) for x in participants) or p.firebase_uid not in participants:
            raise HTTPException(403,'Chat participant access denied')
        if kind=='chats':
            if len(set(participants))!=2 or len(participants)!=2:
                raise HTTPException(400,'A direct chat must contain exactly two unique participants')
            expected_chat_id='chat_'+'_'.join(sorted(participants))
            if b.external_id!=expected_chat_id:
                raise HTTPException(400,'Invalid deterministic chat ID')
            trusted_names={}
            participant_roles={}
            for participant_uid in participants:
                participant=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='firebase',UserIdentity.provider_subject==participant_uid))
                if participant is None:
                    raise HTTPException(404,'A chat participant account was not found')
                participant_user=await db.get(User,participant.user_id)
                if participant_user is None or participant_user.status!='active':
                    raise HTTPException(403,'A chat participant account is not active')
                trusted_names[participant_uid]=participant_user.display_name
                participant_roles[participant_uid]=participant_user.role
            other_uid=next(value for value in participants if value!=p.firebase_uid)
            if p.role=='student' and participant_roles[other_uid] not in {'teacher','admin'}:
                raise HTTPException(403,'Students may start direct chats with teachers only')
            payload['participantNames']=trusted_names
        else:
            chat_ref=b.payload.get('chatId')
            if not isinstance(chat_ref,str) or not chat_ref: raise HTTPException(400,'Invalid chat reference')
            chat=await db.scalar(select(DomainRecord).where(DomainRecord.kind=='chats',DomainRecord.external_id==chat_ref,DomainRecord.is_deleted.is_(False)))
            if chat is None: raise HTTPException(404,'Chat not found')
            chat_participants=chat.payload.get('participantUids',[])
            if p.firebase_uid not in chat_participants or not set(participants).issubset(set(chat_participants)):
                raise HTTPException(403,'Message participants do not match the chat')
    owner=p.user_id if kind in PRIVATE or kind=='classFiles' else None
    x=DomainRecord(kind=kind,owner_user_id=owner,external_id=b.external_id,payload=payload); db.add(x); await db.flush()
    db.add(OutboxEvent(event_type=f'{kind}.created',aggregate_type=kind,aggregate_id=str(x.id),payload={'collection':kind,'document_id':x.external_id or str(x.id),'data':{**payload,'ownerUserId':str(owner) if owner else None,'recordId':str(x.id)}}))
    await db.commit(); await db.refresh(x); return serialize(x)
@app.patch('/v1/records/{kind}/{record_id}')
async def patch_record(kind:str,record_id:UUID,b:RecordPatch,db:AsyncSession=Depends(get_db),p:Principal=Depends(require_active_principal)):
    if kind not in KINDS: raise HTTPException(404,'Unknown resource')
    x=await db.scalar(select(DomainRecord).where(DomainRecord.id==record_id,DomainRecord.kind==kind,DomainRecord.is_deleted.is_(False)))
    if x is None: raise HTTPException(404,'Record not found')
    if kind in STAFF_WRITE and p.role!='admin':
        owns=staff_owns_payload(kind,p,x.payload)
        if kind=='teachers' and not owns and p.role=='teacher' and x.payload.get('firebaseUid') is None:
            telegram_id=x.payload.get('telegramId')
            linked=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='telegram',UserIdentity.provider_subject==str(telegram_id),UserIdentity.user_id==p.user_id)) if telegram_id is not None else None
            owns=linked is not None
        if not (owns and (kind=='classFiles' or p.role=='teacher')):
            raise HTTPException(403,'Record ownership check failed')
    if kind in PRIVATE and p.role!='admin':
        is_owner=x.owner_user_id==p.user_id
        participants=x.payload.get('participantUids',[])
        is_participant=p.firebase_uid in participants if isinstance(participants,list) else False
        if not is_owner and not is_participant: raise HTTPException(403,'Record access denied')
    if kind in {'grades','announcements','teachers','classFiles'} and b.payload is not None and p.role!='admin':
        owner_field={'grades':'teacherUid','announcements':'authorUid','teachers':'firebaseUid','classFiles':'uploaderUid'}[kind]
        old_owner=x.payload.get(owner_field)
        new_owner=b.payload.get(owner_field,old_owner)
        if kind=='teachers' and old_owner is None and new_owner==p.firebase_uid:
            pass  # one-time self-link of an admin-created directory entry
        elif new_owner!=old_owner:
            raise HTTPException(403,'Record ownership cannot be transferred')
    if kind=='chats' and b.payload is not None:
        old_participants=x.payload.get('participantUids',[])
        new_participants=b.payload.get('participantUids',old_participants)
        if new_participants!=old_participants or b.payload.get('participantKeys',x.payload.get('participantKeys',old_participants))!=x.payload.get('participantKeys',old_participants):
            raise HTTPException(403,'Chat participants cannot be changed from the client')
        if set(b.payload)-{'participantNames'}:
            raise HTTPException(403,'Chat metadata can only be updated by the server')
        names=b.payload.get('participantNames',{})
        if not isinstance(names,dict) or set(names)-{p.firebase_uid} or p.firebase_uid not in old_participants:
            raise HTTPException(403,'Participants may update only their own display name')
    if kind=='messages' and b.payload is not None:
        if set(b.payload)-{'readBy'}:
            raise HTTPException(403,'Only readBy can be updated on a message')
        read_by=b.payload.get('readBy',[])
        participants=x.payload.get('participantUids',[])
        old_read_by=x.payload.get('readBy',[])
        if not isinstance(read_by,list) or not all(isinstance(v,str) for v in read_by) or not set(read_by).issubset(set(participants)):
            raise HTTPException(400,'Invalid readBy list')
        if p.firebase_uid not in read_by or not set(read_by).issubset(set(old_read_by)|{p.firebase_uid}) or not set(old_read_by).issubset(set(read_by)):
            raise HTTPException(403,'A participant can only mark their own messages as read')
    if kind=='fileNotifications' and b.payload is not None and p.role!='admin':
        if set(b.payload)-{'read'} or b.payload.get('read') is not True:
            raise HTTPException(403,'Only administrators can update notifications')
    if b.is_deleted is not None and p.role!='admin':
        own_class_file=kind=='classFiles' and x.owner_user_id==p.user_id
        own_teacher_record=kind in {'grades','announcements','teachers'} and p.role=='teacher' and staff_owns_payload(kind,p,x.payload)
        if not (own_class_file or own_teacher_record):
            raise HTTPException(403,'Only the owner or an administrator may delete this record')
    merged_payload={**x.payload,**(b.payload or {})}
    if kind=='chats' and b.payload is not None:
        current_user=await db.get(User,p.user_id)
        names=dict(x.payload.get('participantNames',{}))
        names[p.firebase_uid]=current_user.display_name if current_user else ''
        merged_payload['participantNames']=names
    if b.payload is not None:
        if kind=='grades':
            try:
                score=float(merged_payload.get('score',-1)); max_score=float(merged_payload.get('maxScore',20))
            except (TypeError,ValueError):
                raise HTTPException(400,'Invalid grade score') from None
            if max_score<=0 or score<0 or score>max_score:
                raise HTTPException(400,'Grade score is outside the allowed range')
            student_uid=merged_payload.get('studentUid')
            student_identity=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='firebase',UserIdentity.provider_subject==student_uid)) if isinstance(student_uid,str) else None
            student_user=await db.get(User,student_identity.user_id) if student_identity else None
            teacher_identity=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='firebase',UserIdentity.provider_subject==merged_payload.get('teacherUid')))
            teacher_user=await db.get(User,teacher_identity.user_id) if teacher_identity else None
            if student_user is None or student_user.status!='active' or student_user.role!='student':
                raise HTTPException(403,'Grade target must be an active student')
            if teacher_user is None or teacher_user.status!='active' or teacher_user.role not in {'teacher','admin'}:
                raise HTTPException(403,'Grade author must be an active teacher')
            merged_payload['studentName']=student_user.display_name
            merged_payload['teacherName']=teacher_user.display_name
            correction_id=merged_payload.get('correctionBotFileId')
            if correction_id is not None:
                try: correction_id=int(correction_id)
                except (TypeError,ValueError): raise HTTPException(400,'Invalid correction file reference') from None
                correction_exists=await db.scalar(text('SELECT id FROM files WHERE id=:id'),{'id':correction_id})
                if correction_exists is None: raise HTTPException(404,'Correction file not found')
                merged_payload['correctionBotFileId']=correction_id
        if kind=='announcements' and (not str(merged_payload.get('title','')).strip() or not str(merged_payload.get('body','')).strip()):
            raise HTTPException(400,'Announcement title and body are required')
        if kind=='announcements':
            author_identity=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='firebase',UserIdentity.provider_subject==merged_payload.get('authorUid')))
            author_user=await db.get(User,author_identity.user_id) if author_identity else None
            if author_user is None or author_user.status!='active' or author_user.role not in {'teacher','admin'}:
                raise HTTPException(403,'Announcement author must be an active teacher or administrator')
            merged_payload['authorName']=author_user.display_name
        if kind=='teachers' and (not str(merged_payload.get('name','')).strip() or not str(merged_payload.get('subject','')).strip()):
            raise HTTPException(400,'Teacher name and subject are required')
        if kind=='teachers' and merged_payload.get('firebaseUid'):
            teacher_identity=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='firebase',UserIdentity.provider_subject==merged_payload.get('firebaseUid')))
            teacher_user=await db.get(User,teacher_identity.user_id) if teacher_identity else None
            if teacher_user is None or teacher_user.status!='active' or teacher_user.role not in {'teacher','admin'}:
                raise HTTPException(403,'Teacher directory entry must belong to an active teacher')
            merged_payload['name']=teacher_user.display_name
        if kind=='teachers' and p.role=='teacher' and merged_payload.get('telegramId') is not None:
            linked_telegram=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='telegram',UserIdentity.provider_subject==str(merged_payload['telegramId']),UserIdentity.user_id==p.user_id))
            if linked_telegram is None: raise HTTPException(403,'Telegram ID must belong to the signed-in teacher')
        if kind=='classFiles' and (not str(merged_payload.get('title','')).strip() or not str(merged_payload.get('subject','')).strip()):
            raise HTTPException(400,'File title and subject are required')
        if kind=='classFiles' and p.role!='admin' and merged_payload.get('botFileId')!=x.payload.get('botFileId'):
            raise HTTPException(403,'A class file cannot be reassigned to another bot file')
        if kind=='streams' and not str(merged_payload.get('name','')).strip():
            raise HTTPException(400,'Stream name is required')
    bot_row_id=x.payload.get('botRowId')
    if bot_row_id and kind=='grades':
        if b.is_deleted is True:
            await db.execute(text('DELETE FROM grades WHERE id=:id'),{'id':int(bot_row_id)})
        elif b.payload is not None:
            student_tg=await telegram_id_for_firebase(db,merged_payload.get('studentUid'))
            teacher_tg=await telegram_id_for_firebase(db,merged_payload.get('teacherUid'))
            if student_tg and teacher_tg:
                await db.execute(text("UPDATE grades SET student_id=:student,teacher_id=:teacher,subject=:subject,exam_title=:title,score=:score,max_score=:max_score,correction_title=:correction_title WHERE id=:id"),{
                    'student':student_tg,'teacher':teacher_tg,'subject':str(merged_payload.get('subject','')),'title':str(merged_payload.get('examTitle','')),
                    'score':float(merged_payload.get('score',0)),'max_score':float(merged_payload.get('maxScore',20)),
                    'correction_title':str(merged_payload.get('correctionFileName','')),'id':int(bot_row_id),
                })
    if bot_row_id and kind=='announcements':
        if b.is_deleted is True:
            await db.execute(text('DELETE FROM announcements WHERE id=:id'),{'id':int(bot_row_id)})
        elif b.payload is not None:
            await db.execute(text('UPDATE announcements SET title=:title,body=:body WHERE id=:id'),{'title':str(merged_payload.get('title','')),'body':str(merged_payload.get('body','')),'id':int(bot_row_id)})
    if bot_row_id and kind=='classFiles' and b.is_deleted is True:
        await db.execute(text('DELETE FROM files WHERE id=:id'),{'id':int(bot_row_id)})
    if kind=='config' and x.external_id=='channels' and b.payload is not None:
        await db.execute(text("INSERT INTO channels(key,title,invite_link) VALUES('public_class',:title,:invite) ON CONFLICT(key) DO UPDATE SET title=EXCLUDED.title,invite_link=EXCLUDED.invite_link"),{'title':str(merged_payload.get('publicTitle','')),'invite':str(merged_payload.get('publicInvite',''))})
        await db.execute(text("INSERT INTO channels(key,title,invite_link) VALUES('teachers_only',:title,:invite) ON CONFLICT(key) DO UPDATE SET title=EXCLUDED.title,invite_link=EXCLUDED.invite_link"),{'title':str(merged_payload.get('teachersTitle','')),'invite':str(merged_payload.get('teachersInvite',''))})
    if b.payload is not None: x.payload=merged_payload
    if b.is_deleted is not None: x.is_deleted=b.is_deleted
    x.updated_at=datetime.now(timezone.utc)
    projection={**x.payload,'recordId':str(x.id),'isDeleted':x.is_deleted}
    if x.owner_user_id: projection['ownerUserId']=str(x.owner_user_id)
    db.add(OutboxEvent(event_type=f'{kind}.updated',aggregate_type=kind,aggregate_id=str(x.id),payload={'collection':kind,'document_id':x.external_id or str(x.id),'data':projection}))
    await db.commit(); await db.refresh(x); return serialize(x)
@app.patch('/v1/me/profile')
async def update_my_profile(b:UserProfileUpdate,db:AsyncSession=Depends(get_db),p:Principal=Depends(require_principal)):
    if p.status in {'banned','disabled','rejected'}: raise HTTPException(403,'Account is disabled or rejected')
    user=await db.get(User,p.user_id)
    if user is None: raise HTTPException(404,'User not found')
    if b.display_name is not None: user.display_name=b.display_name.strip()
    if b.stream is not None: user.stream=b.stream.strip()
    if b.subject is not None: user.subject=b.subject.strip()
    telegram_identity=await db.scalar(select(UserIdentity).where(UserIdentity.user_id==user.id,UserIdentity.provider=='telegram'))
    if telegram_identity:
        await db.execute(text("UPDATE bot_users SET role=:role,real_name=:real_name,subject=:subject WHERE telegram_id=:telegram_id"),{'role':user.role,'real_name':user.display_name,'subject':user.subject,'telegram_id':int(telegram_identity.provider_subject)})
    data={'uid':p.firebase_uid,'email':user.email or '', 'realName':user.display_name,'role':user.role,'stream':user.stream,'subject':user.subject,'status':'ok' if user.status=='active' else user.status}
    db.add(OutboxEvent(event_type='user.profile.updated',aggregate_type='user',aggregate_id=str(user.id),payload={'collection':'users','document_id':p.firebase_uid,'data':data}))
    await db.commit()
    return data

@app.post('/v1/chats/{chat_id}/messages')
async def send_chat_message(chat_id:str,b:ChatMessageCreate,db:AsyncSession=Depends(get_db),p:Principal=Depends(require_active_principal)):
    chat=await db.scalar(select(DomainRecord).where(DomainRecord.kind=='chats',DomainRecord.external_id==chat_id,DomainRecord.is_deleted.is_(False)).with_for_update())
    if chat is None: raise HTTPException(404,'Chat not found')
    participants=chat.payload.get('participantUids',[])
    if not isinstance(participants,list) or p.firebase_uid not in participants: raise HTTPException(403,'Chat participant access denied')
    user=await db.get(User,p.user_id)
    now=datetime.now(timezone.utc)
    message_id=uuid4()
    message_payload={'chatId':chat_id,'participantUids':participants,'senderUid':p.firebase_uid,'senderName':user.display_name if user else '', 'text':b.text.strip(),'createdAt':now.isoformat(),'readBy':[p.firebase_uid]}
    message=DomainRecord(kind='messages',owner_user_id=p.user_id,external_id=str(message_id),payload=message_payload)
    chat.payload={**chat.payload,'lastMessage':b.text.strip(),'lastMessageAt':now.isoformat(),'updatedAt':now.isoformat()}
    db.add(message)
    await db.flush()
    message_data={**message_payload,'recordId':str(message.id),'ownerUserId':str(p.user_id)}
    chat_data={**chat.payload,'recordId':str(chat.id),'ownerUserId':str(chat.owner_user_id) if chat.owner_user_id else None}
    db.add_all([
        OutboxEvent(event_type='messages.created',aggregate_type='messages',aggregate_id=str(message.id),payload={'collection':'messages','document_id':str(message_id),'data':message_data}),
        OutboxEvent(event_type='chats.updated',aggregate_type='chats',aggregate_id=str(chat.id),payload={'collection':'chats','document_id':chat_id,'data':chat_data}),
    ])
    await db.commit()
    return serialize(message)

@app.get('/v1/chats/{chat_id}/messages')
async def list_chat_messages(chat_id:str,limit:int=Query(100,ge=1,le=100),offset:int=Query(0,ge=0),db:AsyncSession=Depends(get_db),p:Principal=Depends(require_active_principal)):
    chat=await db.scalar(select(DomainRecord).where(DomainRecord.kind=='chats',DomainRecord.external_id==chat_id,DomainRecord.is_deleted.is_(False)))
    if chat is None: raise HTTPException(404,'Chat not found')
    participants=chat.payload.get('participantUids',[])
    if p.role!='admin' and p.firebase_uid not in participants: raise HTTPException(403,'Chat participant access denied')
    q=select(DomainRecord).where(DomainRecord.kind=='messages',DomainRecord.is_deleted.is_(False),DomainRecord.payload['chatId'].as_string()==chat_id)
    total=await db.scalar(select(func.count()).select_from(q.subquery()))
    rows=(await db.scalars(q.order_by(DomainRecord.created_at.asc()).offset(offset).limit(limit))).all()
    return {'items':[serialize(x) for x in rows],'total':total or 0,'limit':limit,'offset':offset}

@app.get('/v1/chats/unread-count')
async def unread_chat_count(db:AsyncSession=Depends(get_db),p:Principal=Depends(require_active_principal)):
    q=select(func.count()).select_from(DomainRecord).where(
        DomainRecord.kind=='messages',DomainRecord.is_deleted.is_(False),
        DomainRecord.payload['senderUid'].as_string()!=p.firebase_uid,
        cast(DomainRecord.payload,JSONB).contains({'participantUids':[p.firebase_uid]}),
        ~cast(DomainRecord.payload,JSONB).contains({'readBy':[p.firebase_uid]}),
    )
    count=await db.scalar(q)
    return {'unread_count':count or 0}

@app.get('/v1/admin/users')
async def admin_users(limit:int=Query(50,ge=1,le=100),offset:int=Query(0,ge=0),db:AsyncSession=Depends(get_db),p:Principal=Depends(require_roles('admin','teacher'))):
    query=select(User).order_by(User.created_at.desc())
    if p.role=='teacher':
        query=query.where(User.role=='student')
    users=(await db.scalars(query.offset(offset).limit(limit))).all()
    items=[]
    for u in users:
        identity=await db.scalar(select(UserIdentity).where(UserIdentity.user_id==u.id,UserIdentity.provider=='firebase'))
        items.append({'id':str(u.id),'uid':identity.provider_subject if identity else None,'realName':u.display_name,'display_name':u.display_name,'email':u.email,'role':u.role,'status':'ok' if u.status=='active' else u.status,'stream':u.stream,'subject':u.subject,'is_banned':u.is_banned,'created_at':u.created_at.isoformat()})
    return {'items':items}
@app.patch('/v1/admin/users/{user_id}')
async def set_user_role(user_id:UUID,b:UserRoleUpdate,db:AsyncSession=Depends(get_db),p:Principal=Depends(require_roles('admin'))):
    u=await db.get(User,user_id)
    if u is None: raise HTTPException(404,'User not found')
    u.role=b.role; u.status=b.status; u.is_banned=(b.status=='banned')
    if b.stream is not None: u.stream=b.stream.strip()
    if b.subject is not None: u.subject=b.subject.strip()
    telegram_identity=await db.scalar(select(UserIdentity).where(UserIdentity.user_id==u.id,UserIdentity.provider=='telegram'))
    if telegram_identity:
        await db.execute(text("UPDATE bot_users SET role=:role,real_name=:real_name,subject=:subject,is_banned=:banned WHERE telegram_id=:telegram_id"),{'role':u.role,'real_name':u.display_name,'subject':u.subject,'banned':1 if u.status in {'banned','disabled','rejected'} else 0,'telegram_id':int(telegram_identity.provider_subject)})
    identity=await db.scalar(select(UserIdentity).where(UserIdentity.user_id==u.id,UserIdentity.provider=='firebase'))
    if identity:
        data={'uid':identity.provider_subject,'email':u.email or '', 'realName':u.display_name,'role':u.role,'stream':u.stream,'subject':u.subject,'status':'ok' if u.status=='active' else u.status}
        db.add(OutboxEvent(event_type='user.role.updated',aggregate_type='user',aggregate_id=str(u.id),payload={'collection':'users','document_id':identity.provider_subject,'data':data}))
    await db.commit(); return {'id':str(u.id),'role':u.role,'status':u.status}


@app.patch('/v1/admin/users/firebase/{firebase_uid}')
async def set_user_by_firebase_uid(firebase_uid:str,b:UserRoleUpdate,db:AsyncSession=Depends(get_db),p:Principal=Depends(require_roles('admin'))):
    identity=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='firebase',UserIdentity.provider_subject==firebase_uid))
    if identity is None: raise HTTPException(404,'Firebase user not found')
    user=await db.get(User,identity.user_id)
    if user is None: raise HTTPException(404,'User not found')
    user.role=b.role; user.status=b.status; user.is_banned=(b.status=='banned')
    if b.stream is not None: user.stream=b.stream.strip()
    if b.subject is not None: user.subject=b.subject.strip()
    telegram_identity=await db.scalar(select(UserIdentity).where(UserIdentity.user_id==user.id,UserIdentity.provider=='telegram'))
    if telegram_identity:
        await db.execute(text("UPDATE bot_users SET role=:role,real_name=:real_name,subject=:subject,is_banned=:banned WHERE telegram_id=:telegram_id"),{'role':user.role,'real_name':user.display_name,'subject':user.subject,'banned':1 if user.status in {'banned','disabled','rejected'} else 0,'telegram_id':int(telegram_identity.provider_subject)})
    status='ok' if user.status=='active' else user.status
    data={'uid':firebase_uid,'email':user.email or '', 'realName':user.display_name,'role':user.role,'stream':user.stream,'subject':user.subject,'status':status}
    db.add(OutboxEvent(event_type='user.admin.updated',aggregate_type='user',aggregate_id=str(user.id),payload={'collection':'users','document_id':firebase_uid,'data':data}))
    await db.commit()
    return {'uid':firebase_uid,'role':user.role,'status':status,'stream':user.stream,'subject':user.subject}

@app.get('/v1/identities/telegram/{telegram_id}')
async def get_telegram_identity(telegram_id:int,db:AsyncSession=Depends(get_db),p:Principal=Depends(require_active_principal)):
    identity=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='telegram',UserIdentity.provider_subject==str(telegram_id)))
    if identity is None: raise HTTPException(404,'Telegram account is not linked to an app user')
    user=await db.get(User,identity.user_id)
    if user is None or user.status!='active' or user.role!='teacher': raise HTTPException(404,'Linked teacher account not found')
    return {'firebase_uid':(await db.scalar(select(UserIdentity.provider_subject).where(UserIdentity.user_id==user.id,UserIdentity.provider=='firebase'))),'real_name':user.display_name,'role':user.role,'stream':user.stream,'subject':user.subject}

@app.post('/v1/link/telegram/session')
async def link_telegram_session(b:TelegramSessionLinkRequest,db:AsyncSession=Depends(get_db),p:Principal=Depends(require_principal)):
    # A Telegram session token is issued only after the user approves a login
    # from their own Telegram account. Together with this Firebase ID token it
    # proves control of both sessions; no Telegram ID is accepted from the app.
    result=await db.execute(text("""
        SELECT s.telegram_id, u.role, u.real_name, u.subject, u.is_banned
        FROM auth_sessions s JOIN bot_users u ON u.telegram_id=s.telegram_id
        WHERE s.token=:token AND s.status='approved' AND s.token_expires_at>NOW()
        LIMIT 1
    """),{'token':b.telegram_session_token})
    tg=result.mappings().first()
    if tg is None: raise HTTPException(401,'Telegram session is invalid or expired')
    if tg['is_banned']: raise HTTPException(403,'Telegram account is disabled')
    auth_info=p.claims.get('firebase') if isinstance(p.claims.get('firebase'),dict) else {}
    is_anonymous=auth_info.get('sign_in_provider') == 'anonymous'
    if p.status in {'banned','disabled','rejected'}:
        raise HTTPException(403,'Account is disabled or rejected')
    if not is_anonymous and p.status != 'active':
        raise HTTPException(403,'Your account must be approved before linking Telegram')
    telegram_id=int(tg['telegram_id'])
    existing=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='telegram',UserIdentity.provider_subject==str(telegram_id)))
    if existing and existing.user_id!=p.user_id: raise HTTPException(409,'This Telegram account is already linked to another account')
    other=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='telegram',UserIdentity.user_id==p.user_id))
    if other and other.provider_subject!=str(telegram_id): raise HTTPException(409,'This account already has a different Telegram account linked')
    if p.status in {'disabled','banned','rejected'}: raise HTTPException(403,'Account is disabled or rejected')
    if existing is None:
        db.add(UserIdentity(user_id=p.user_id,provider='telegram',provider_subject=str(telegram_id)))
    user=await db.get(User,p.user_id)
    if user is None: raise HTTPException(404,'Account not found')
    is_bootstrap_admin=p.firebase_uid in get_settings().admin_uid_list
    if is_anonymous:
        user.role='admin' if is_bootstrap_admin else str(tg['role'])
        user.status='active'
        user.is_banned=False
    user.display_name=str(tg['real_name'] or user.display_name or '')[:160]
    if tg['subject']:
        user.subject=str(tg['subject'])[:120]
    await db.execute(
        text("UPDATE bot_users SET role=:role,real_name=:real_name,subject=:subject,is_banned=0 WHERE telegram_id=:telegram_id"),
        {'role':user.role,'real_name':user.display_name,'subject':user.subject,'telegram_id':telegram_id},
    )
    identity_payload={'collection':'identities','document_id':f'tg_{telegram_id}','data':{'firebaseUid':p.firebase_uid,'telegramId':telegram_id,'realName':user.display_name,'role':user.role}}
    profile_payload={'collection':'users','document_id':p.firebase_uid,'data':{'uid':p.firebase_uid,'email':user.email or '','realName':user.display_name,'role':user.role,'stream':user.stream,'subject':user.subject,'status':'ok','provider':'telegram','telegramId':telegram_id}}
    identity_event=OutboxEvent(event_type='identity.linked',aggregate_type='telegram_identity',aggregate_id=str(telegram_id),payload=identity_payload)
    profile_event=OutboxEvent(event_type='profile.linked',aggregate_type='user',aggregate_id=str(user.id),payload=profile_payload)
    db.add_all([identity_event,profile_event]); await db.commit()
    response_user={'uid':p.firebase_uid,'email':user.email or '', 'realName':user.display_name,'role':user.role,'subject':user.subject,'telegramId':telegram_id}
    # Try immediate projection for the login path; if Firebase is temporarily
    # unavailable, the committed outbox events remain retryable by the job.
    from .outbox import _publish_firestore
    for event in (identity_event,profile_event):
        try:
            await asyncio.to_thread(_publish_firestore,event)
            event.processed_at=datetime.now(timezone.utc)
            await db.commit()
        except Exception:
            try:
                await db.rollback()
            except Exception:
                pass
    return {'status':'active','user':response_user}

@app.post('/v1/link/telegram/challenge')
async def create_telegram_link_challenge(db:AsyncSession=Depends(get_db),p:Principal=Depends(require_principal)):
    if p.status != 'active':
        raise HTTPException(403,'Your account must be approved before linking Telegram')
    auth_info=p.claims.get('firebase') if isinstance(p.claims.get('firebase'),dict) else {}
    if auth_info.get('sign_in_provider') == 'anonymous':
        raise HTTPException(403,'Sign in with an email or Google account before linking Telegram')
    existing_link=await db.scalar(select(UserIdentity).where(UserIdentity.provider=='telegram',UserIdentity.user_id==p.user_id))
    if existing_link:
        raise HTTPException(409,'A Telegram account is already linked to this account')
    # The one-time code is shown only to the authenticated Firebase user.
    # The bot consumes it only from a real Telegram update, proving control
    # of both accounts without trusting a client-supplied Telegram ID.
    recent=await db.scalar(select(TelegramLinkChallenge).where(TelegramLinkChallenge.user_id==p.user_id).order_by(TelegramLinkChallenge.created_at.desc()).limit(1))
    if recent and recent.created_at > datetime.now(timezone.utc)-timedelta(seconds=30):
        raise HTTPException(429,'Please wait before creating another Telegram link code')
    code=secrets.token_urlsafe(24)
    challenge=TelegramLinkChallenge(user_id=p.user_id,code_hash=hashlib.sha256(code.encode()).hexdigest(),expires_at=datetime.now(timezone.utc)+timedelta(minutes=10))
    db.add(challenge); await db.commit()
    return {'code':code,'expires_in_seconds':600,'instruction':'أرسل إلى البوت: /link ثم مسافة ثم الرمز'}

@app.get('/')
async def root(): return {'service':'KISM Central API','docs':'/docs','health':'/health/live'}
