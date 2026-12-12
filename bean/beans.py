from pathlib import Path
from peewee import *
import datetime
from pydantic import BaseModel as PydanticBaseModel
config_path = Path(__file__).resolve().parent.parent / "config/lively_config.json"
def init_db():
    import utils.config as config

    db = SqliteDatabase(
        config.load_config(config_path,"database_name")+'.db',
        pragmas={
        'journal_mode': 'wal',  # 写前日志，提高并发
        'cache_size': -1024 * 64,  # 64MB缓存
        'foreign_keys': 1,  # 启用外键约束
        'ignore_check_constraints': 0,
        'synchronous': 0  # 平衡性能和数据安全
    })
    return db
db = init_db()
class BaseModel(Model):
    class Meta:
        database = db

class Novel(BaseModel):
    id = AutoField(primary_key=True)
    chapter_names = TextField(verbose_name="分片小说的章节名")
    section_data_json = TextField(verbose_name="分片数据，负责传给大模型分析的")
    after_analysis_data_json = TextField(verbose_name="大模型解析后的数据")
    create_time = DateTimeField(default=datetime.datetime.now, verbose_name="创建时间")
    novel_name = CharField(max_length=100,verbose_name="小说名")
    current_state = IntegerField(verbose_name="当前数据状态，1 已分片待解析，2 已解析待合成，3 已合成语音")
    class Meta:
        table_name = 'novels'
        order_by = ('create_time',)
        indexes = (
            (('novel_name', 'current_state'), False),  # 复合索引
        )

class Role(BaseModel):
    id = AutoField(primary_key=True)
    novel_name = CharField(max_length=100,verbose_name="小说名",index=True)
    role_name = CharField(max_length=50,index=True,verbose_name="角色名称")
    role_count = IntegerField(verbose_name="角色出现次数")
    gender = CharField(max_length=2,verbose_name="角色性别")
    is_bind = BooleanField(verbose_name="是否绑定了对应的角色声音")
    bind_audio_name = CharField(max_length=100,verbose_name="对应角色声音的名称",index=True)
    chapter_count = IntegerField(verbose_name="对应章节的数量")
    presence_rate = DoubleField(verbose_name="角色出场率")
    create_time = DateTimeField(default=datetime.datetime.now, verbose_name="创建时间")
    class Meta:
        table_name = 'roles'

class NovelName(BaseModel):
    id = AutoField(primary_key=True)
    novel_name = TextField(verbose_name="小说名字",unique=True,index=True)
    create_time = DateTimeField(default=datetime.datetime.now, verbose_name="创建时间")
    class Meta:
        table_name = 'novel_names'
        order_by = ('create_time',)

class RoleAudio(BaseModel):
    id = AutoField(primary_key=True)
    role_name = TextField(verbose_name="音频角色名",unique=True,index=True)
    audio_path = TextField(verbose_name="音频文件路径")
    gender = CharField(max_length=2,verbose_name="角色性别",index=True)
    audio_text = TextField(verbose_name="角色音频的文本内容")
    citation_count = IntegerField(verbose_name="角色音频被使用的次数")
    audio_uri = TextField(verbose_name="项目播放路径")
    create_time = DateTimeField(default=datetime.datetime.now, verbose_name="创建时间")
    class Meta:
        table_name = 'role_audios'
        order_by = ('create_time',)

class ScheduledTask(BaseModel):
    id = AutoField(primary_key=True)
    job_id = CharField(max_length=100, unique=True, verbose_name="任务ID")
    job_type = CharField(max_length=20, verbose_name="任务类型(parse/generate)")
    cron = CharField(max_length=100, verbose_name="Cron表达式")
    novel_name = CharField(max_length=100, verbose_name="小说名称")
    chapter_count = IntegerField(verbose_name="章节数量")
    thread_count = IntegerField(default=4, verbose_name="线程数量")
    generate_all = BooleanField(default=False, verbose_name="按导入顺序批量生成")
    auto_shutdown = BooleanField(default=False, verbose_name="完成后自动关机")
    is_active = BooleanField(default=True, verbose_name="是否启用")
    create_time = DateTimeField(default=datetime.datetime.now, verbose_name="创建时间")
    update_time = DateTimeField(default=datetime.datetime.now, verbose_name="更新时间")
    
    class Meta:
        table_name = 'scheduled_tasks'
        order_by = ('create_time',)

class WatchdogTask(BaseModel):
    id = AutoField(primary_key=True)
    job_id = CharField(max_length=100, unique=True)
    novel_name = CharField(max_length=100)
    thread_count = IntegerField(default=4)
    total_chapters = IntegerField()
    completed_chapters = IntegerField(default=0)
    is_running = BooleanField(default=False)
    create_time = DateTimeField(default=datetime.datetime.now)
    update_time = DateTimeField(default=datetime.datetime.now)

    class Meta:
        table_name = 'watchdog_tasks'

db.create_tables([Novel,Role,NovelName,RoleAudio,ScheduledTask,WatchdogTask])


def _ensure_scheduled_task_columns():
    """兼容已有 SQLite 数据库，按需补充 scheduled_tasks 新增列。"""
    cursor = db.execute_sql("PRAGMA table_info(scheduled_tasks)")
    existing_cols = {row[1] for row in cursor.fetchall()}
    if "auto_shutdown" not in existing_cols:
        db.execute_sql("ALTER TABLE scheduled_tasks ADD COLUMN auto_shutdown INTEGER DEFAULT 0")
    if "generate_all" not in existing_cols:
        db.execute_sql("ALTER TABLE scheduled_tasks ADD COLUMN generate_all INTEGER DEFAULT 0")


_ensure_scheduled_task_columns()


def get_db():
    return db
