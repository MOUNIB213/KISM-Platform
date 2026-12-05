from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
class Settings(BaseSettings):
    app_env: str='development'
    database_url: str
    firebase_project_id: str=''
    firebase_service_account_json: str=''
    cors_origins: str=''
    sync_poll_seconds: int=3
    admin_firebase_uids: str=''
    max_page_size: int=100
    model_config=SettingsConfigDict(env_file='.env',extra='ignore')
    @property
    def normalized_database_url(self):
        value=self.database_url.strip()
        url=make_url(value)
        if url.drivername in {'postgres','postgresql'}:
            url=url.set(drivername='postgresql+asyncpg')
        # Neon examples commonly include libpq-only query flags. asyncpg uses
        # `ssl` instead of `sslmode` and does not need channel_binding.
        query=dict(url.query)
        sslmode=query.pop('sslmode',None)
        query.pop('channel_binding',None)
        if sslmode and 'ssl' not in query:
            query['ssl']=sslmode
        return url.set(query=query).render_as_string(hide_password=False)
    @property
    def cors_origin_list(self): return [x.strip() for x in self.cors_origins.split(',') if x.strip()]
    @property
    def admin_uid_list(self): return {x.strip() for x in self.admin_firebase_uids.split(',') if x.strip()}
@lru_cache
def get_settings(): return Settings()
