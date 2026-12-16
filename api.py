
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.middleware.cors import CORSMiddleware
from bean.beans import RoleAudio, Role, Novel, get_db, NovelName
from logger import init_logger, log, log_error, close_logger
from fastapi import Body, FastAPI, Form, HTTPException, status, Query, UploadFile, WebSocket
from pydantic import BaseModel, ConfigDict
from pydantic import Field as PydanticField
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from typing import List, Optional
from peewee import *
import datetime
import json
import asyncio

from generate_audio import (
    update_audio_role,
    load_role_audio,
    generate_chapter_audio,
    create_luxtts_model,
    close_luxtts_model,
    run_multithread_chapters,
    get_gpu_resource_profile,
    estimate_gpu_resources,
)
from parse_text import async_parse_text, parse_novel_data_bind_role_audio
from utils.common import (
    BUILTIN_CHAPTER_TEMPLATES,
    build_novel_sections,
    compute_novel_split_plan,
    decode_novel_bytes,
    execute_batch_auto_split,
    execute_novel_split_with_id_shift,
    parse_section_lines_from_json,
    plan_batch_auto_split,
    purge_novel_records,
    save_novel_sections_to_db,
    scan_overlimit_novels,
    split_chapters_by_regex,
    split_novel_text_by_content_list,
    sum_text_len,
)
from scheduler_tasks import (
    add_parse_job,
    add_generate_job,
    add_multithread_generate_job,
    add_watchdog_job,
    remove_job,
    get_all_jobs,
    get_parse_task_status,
    get_generate_task_status,
    get_multithread_generate_task_status,
    get_watchdog_task_status,
    start_scheduler,
    execute_parse_task,
    execute_generate_task,
    execute_multithread_generate_task,
    set_server_instance,
    clear_server_instance,
    stop_scheduler,
    get_task_details,
    get_all_task_details,
    get_task_logs,
    clear_task_logs
)
from utils.config import load_config
from utils.system import (
    schedule_system_shutdown,
    get_shutdown_status,
    cancel_system_shutdown,
    confirm_immediate_shutdown,
)

db = get_db()


# 导入您的数据库模型
# from your_model_file import db, Novel, Role, NovelName, RoleAudio

# ============ Pydantic 模型定义 ============

# ============ Pydantic 模型定义（使用 V2 语法） ============

# Novel 相关的 Pydantic 模型
class NovelBase(BaseModel):
    chapter_names: str = PydanticField(..., title="章节名", description="分片小说的章节名")
    section_data_json: str = PydanticField(..., title="分片数据", description="负责传给大模型分析的")
    after_analysis_data_json: Optional[str] = PydanticField(None, title="解析后数据", description="大模型解析后的数据")
    novel_name: str = PydanticField(..., max_length=100, title="小说名")
    current_state: int = PydanticField(..., ge=1, le=3, title="当前数据状态",
                               description="1 已分片待解析，2 已解析待合成，3 已合成语音")


class NovelCreate(NovelBase):
    pass


class NovelUpdate(BaseModel):
    chapter_names: Optional[str] = PydanticField(None, title="章节名")
    section_data_json: Optional[str] = PydanticField(None, title="分片数据")
    after_analysis_data_json: Optional[str] = PydanticField(None, title="解析后数据")
    novel_name: Optional[str] = PydanticField(None, max_length=100, title="小说名")
    current_state: Optional[int] = PydanticField(None, ge=1, le=3, title="当前数据状态")


class NovelResponse(NovelBase):
    id: int
    create_time: datetime.datetime

    # Pydantic V2 使用 ConfigDict
    model_config = ConfigDict(from_attributes=True)


# Role 相关的 Pydantic 模型
class RoleBase(BaseModel):
    novel_name: str = PydanticField(..., max_length=100, title="小说名")
    role_name: str = PydanticField(..., max_length=50, title="角色名称")
    role_count: int = PydanticField(..., ge=0, title="角色出现次数")
    gender: str = PydanticField(..., max_length=2, title="角色性别")
    is_bind: bool = PydanticField(False, title="是否绑定角色声音")
    bind_audio_name: Optional[str] = PydanticField(None, max_length=100, title="角色声音名称")
    chapter_count: int = PydanticField(..., ge=0, title="对应章节数量")
    presence_rate: float = PydanticField(0.0, title="角色出场率", description="角色在小说中的出场比率")


class RoleCreate(RoleBase):
    pass


class RoleUpdate(BaseModel):
    novel_name: Optional[str] = PydanticField(None, max_length=100)
    role_name: Optional[str] = PydanticField(None, max_length=50)
    role_count: Optional[int] = PydanticField(None, ge=0)
    gender: Optional[str] = PydanticField(None, max_length=2)
    is_bind: Optional[bool] = None
    bind_audio_name: Optional[str] = PydanticField(None, max_length=100)
    chapter_count: Optional[int] = PydanticField(None, ge=0)
    presence_rate: Optional[float] = PydanticField(None, title="角色出场率")


class RoleResponse(RoleBase):
    id: int
    create_time: datetime.datetime

    model_config = ConfigDict(from_attributes=True)


# NovelName 相关的 Pydantic 模型
class NovelNameBase(BaseModel):
    novel_name: str = PydanticField(..., title="小说名字")


class NovelNameCreate(NovelNameBase):
    pass


class NovelNameUpdate(BaseModel):
    novel_name: Optional[str] = PydanticField(None, title="小说名字")


class NovelNameResponse(NovelNameBase):
    id: int
    create_time: datetime.datetime

    model_config = ConfigDict(from_attributes=True)


# RoleAudio 相关的 Pydantic 模型
class RoleAudioBase(BaseModel):
    role_name: str = PydanticField(..., title="音频角色名")
    audio_path: str = PydanticField(..., title="音频文件路径")
    gender: str = PydanticField(..., max_length=2, title="角色性别")
    audio_text: str = PydanticField(..., title="角色音频的文本内容")
    citation_count: int = PydanticField(0, ge=0, title="角色音频被使用的次数")
    audio_uri: str = PydanticField(None, title="项目播放路径")


class RoleAudioCreate(RoleAudioBase):
    pass


class RoleAudioUpdate(BaseModel):
    role_name: Optional[str] = PydanticField(None, title="音频角色名")
    audio_path: Optional[str] = PydanticField(None, title="音频文件路径")
    gender: Optional[str] = PydanticField(None, max_length=2, title="角色性别")
    audio_text: Optional[str] = PydanticField(None, title="角色音频的文本内容")
    citation_count: Optional[int] = PydanticField(None, ge=0, title="被使用的次数")


class RoleAudioResponse(RoleAudioBase):
    id: int
    create_time: datetime.datetime

    model_config = ConfigDict(from_attributes=True)


class RoleAudioWithBindResponse(RoleAudioResponse):
    """绑定音频下拉框使用的响应模型"""
    bound_novel_role_name: Optional[str] = PydanticField(None, title="当前小说中绑定该音频的小说角色名")
    is_bound_in_novel: bool = PydanticField(False, title="当前小说中是否已绑定小说角色")


class PaginatedRoleAudioResponse(BaseModel):
    items: List[RoleAudioResponse]
    total: int

class PaginatedNovelNameResponse(BaseModel):
    items: List[NovelNameResponse]
    total: int

class BatchGenerateRequest(BaseModel):
    novel_names: Optional[List[str]] = None

server = ""
model_lock = asyncio.Lock()
batch_generate_lock = asyncio.Lock()
batch_generate_task: Optional[asyncio.Task] = None
batch_generate_status = {
    "running": False,
    "mode": "",
    "novel_names": [],
    "current_novel": "",
    "current_novel_index": 0,
    "total_novels": 0,
    "completed_chapters": 0,
    "total_chapters": 0,
    "success_count": 0,
    "fail_count": 0,
}

# ============ 看门狗启动恢复功能 ============
def cleanup_temp_wavs():
    """清理temp目录下的wav文件"""
    temp_dir = Path(__file__).resolve().parent / "temp"
    if temp_dir.exists():
        for wav_file in temp_dir.glob("*.wav"):
            try:
                wav_file.unlink()
                log(f"清理临时音频文件: {wav_file.name}")
            except Exception as e:
                log_error(f"清理临时文件失败: {e}")

async def restore_watchdog_tasks():
    """恢复看门狗任务

    逻辑：
    1. 数据库有 RTF 看门狗任务(scheduled_tasks) + 开关打开 → 恢复生成音频任务
    2. 数据库没有 RTF 看门狗任务 + 开关打开 → 不执行恢复，删除所有看门狗数据
    3. 数据库没有 RTF 看门狗任务 + 开关关闭 → 不执行恢复，删除 watchdog_tasks 数据
    4. 数据库有 RTF 看门狗任务 + 开关关闭 → 删除 watchdog_tasks 数据
    """
    from bean import beans
    from scheduler_tasks import execute_watchdog_task
    WatchdogTask = beans.WatchdogTask
    ScheduledTask = beans.ScheduledTask

    config_path = Path(__file__).resolve().parent / "config/lively_config.json"
    auto_recovery = load_config(config_path, "watchdog_auto_recovery")

    if auto_recovery is None:
        auto_recovery = True  # 默认开启

    log(f"🔍 [恢复调试] watchdog_auto_recovery = {auto_recovery}")

    db = get_db()

    # 检查 scheduled_tasks 中是否有看门狗定时任务
    watchdog_scheduled = ScheduledTask.select().where(ScheduledTask.job_type == 'watchdog')
    has_watchdog_scheduled = len(list(watchdog_scheduled)) > 0

    log(f"🔍 [恢复调试] scheduled_tasks 中有 {len(list(watchdog_scheduled))} 个看门狗定时任务")

    # 情况2/3: 数据库没有 RTF 看门狗定时任务
    if not has_watchdog_scheduled:
        if auto_recovery:
            # 情况2: 没有看门狗定时任务 + 开关打开 → 删除所有看门狗数据，不执行恢复
            with db.atomic():
                deleted_watchdog = WatchdogTask.delete().execute()
            log(f"⚠️ 数据库中无看门狗定时任务，删除 {deleted_watchdog} 条 watchdog_tasks 记录，不执行恢复")
            await manager.send_message(json.dumps({
                "type": "watchdog_recovery",
                "message": f"无看门狗定时任务，已清理 watchdog_tasks",
                "duration": 5
            }))
        else:
            # 情况3: 没有看门狗定时任务 + 开关关闭 → 删除 watchdog_tasks 数据
            with db.atomic():
                deleted = WatchdogTask.delete().execute()
            log(f"⚠️ 数据库中无看门狗定时任务，开关已关闭，删除 {deleted} 条 watchdog_tasks 记录")
        return

    # 情况4: 有看门狗定时任务 + 开关关闭 → 只删除 watchdog_tasks 数据
    if not auto_recovery:
        with db.atomic():
            deleted = WatchdogTask.delete().execute()
        log(f"⚠️ 看门狗定时任务存在但开关已关闭，删除 {deleted} 条 watchdog_tasks 记录，不执行恢复")
        await manager.send_message(json.dumps({
            "type": "watchdog_recovery",
            "message": f"开关已关闭，已清理 watchdog_tasks",
            "duration": 5
        }))
        return

    # 情况1: 有看门狗定时任务 + 开关打开 → 恢复执行批量生成任务
    log(f"✅ 找到看门狗定时任务，开关已打开，准备恢复...")

    # 读取 watchdog_tasks 中未完成的任务
    running_tasks = WatchdogTask.select().where(WatchdogTask.is_running == True)

    if len(running_tasks) == 0:
        # watchdog_tasks 中没有恢复记录（首次启动或已完成）
        log(f"⚠️ watchdog_tasks 中无恢复记录，不执行生成任务恢复")
        await manager.send_message(json.dumps({
            "type": "watchdog_recovery",
            "message": f"无恢复记录，看门狗定时任务已就绪",
            "duration": 5
        }))
        return

    for task in running_tasks:
        remaining_chapters = task.total_chapters - task.completed_chapters
        if remaining_chapters <= 0:
            # 任务已完成，标记为未运行
            WatchdogTask.update(is_running=False).where(WatchdogTask.id == task.id).execute()
            msg = f"看门狗任务已完成: {task.novel_name}"
            log(msg)
            await manager.send_message(json.dumps({
                "type": "watchdog_recovery",
                "message": msg,
                "duration": 5
            }))
            continue

        msg = f"🔄 恢复看门狗任务: {task.novel_name}, 线程: {task.thread_count}, 进度: {task.completed_chapters}/{task.total_chapters}，剩余: {remaining_chapters} 章"
        log(msg)
        await manager.send_message(json.dumps({
            "type": "watchdog_recovery",
            "message": msg,
            "duration": 5
        }))

        # 实际执行恢复任务
        try:
            db_task = ScheduledTask.select().where(ScheduledTask.job_id == task.job_id).first()
            task_auto_shutdown = bool(getattr(db_task, 'auto_shutdown', False)) if db_task else False
            task_generate_all = (
                bool(getattr(db_task, 'generate_all', False))
                if db_task
                else (task.job_id == 'watchdog_all' and not (task.novel_name or '').strip())
            )
            loop = asyncio.get_event_loop()
            loop.create_task(execute_watchdog_task(
                job_id=task.job_id,
                novel_name=task.novel_name,
                chapter_count=remaining_chapters,
                thread_count=task.thread_count,
                log_callback=None,
                is_recovery=True,
                existing_completed=task.completed_chapters,
                auto_shutdown=task_auto_shutdown,
                generate_all=task_generate_all
            ))
            log(f"🐕 已启动恢复任务: job_id={task.job_id}, 剩余 {remaining_chapters} 章 (已完成 {task.completed_chapters} 章, generate_all={task_generate_all}, auto_shutdown={task_auto_shutdown})")
        except Exception as e:
            log_error(f"❌ 恢复看门狗任务失败: {e}")



# ============ FastAPI 应用 ============
@asynccontextmanager
async def lifespan(app: FastAPI):
    global server
    """应用生命周期管理"""
    init_logger()
    log("="*80)
    log("服务器启动")
    log("="*80)

    if db.is_closed():
        print("Starting up, connecting to database...")
        log("Starting up, connecting to database...")
        db.connect()
        print("Database connected")
        log("Database connected")
    else:
        print("Database already connected")
        log("Database already connected")
    # todo 音频模型（LuxTTS-ONNX + DirectML，适配 AMD RX 9070 XT 等 DX12 显卡）
    if server == "":
        print("加载模型......")
        log("加载模型......")
        server = await asyncio.to_thread(create_luxtts_model)

    set_server_instance(server)
    start_scheduler()

    # 启动时清理temp目录
    cleanup_temp_wavs()
    # 启动时恢复看门狗任务
    asyncio.create_task(restore_watchdog_tasks())

    yield

    # 关闭时执行
    if batch_generate_task is not None and not batch_generate_task.done():
        batch_generate_task.cancel()
        try:
            await batch_generate_task
        except asyncio.CancelledError:
            pass
    stop_scheduler()
    if not db.is_closed():
        print("Shutting down, closing database...")
        log("Shutting down, closing database...")
        db.close()
        print("Database closed")
        log("Database closed")
    print("关闭模型......")
    log("关闭模型......")
    close_luxtts_model(server)

    log("="*80)
    log("服务器关闭")
    log("="*80)
    close_logger()

# ============ FastAPI 应用 ============
app = FastAPI(
    title="Novel Audio System API",
    version="1.0.0",
    lifespan=lifespan  # 使用新的 lifespan 参数
)

# ============ 辅助函数 ============
def get_novel_or_404(novel_id: int) -> Novel:
    """获取小说，不存在时抛出404"""
    try:
        return Novel.get_by_id(novel_id)
    except Novel.DoesNotExist:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Novel with id {novel_id} not found"
        )
    except Exception as e:
        log_error(f"获取小说失败 (novel_id={novel_id}): {str(e)}")
        raise

def get_role_or_404(role_id: int) -> Role:
    """获取角色，不存在时抛出404"""
    try:
        return Role.get_by_id(role_id)
    except Role.DoesNotExist:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Role with id {role_id} not found"
        )
    except Exception as e:
        log_error(f"获取角色失败 (role_id={role_id}): {str(e)}")
        raise

def get_novel_name_or_404(novel_name_id: int) -> NovelName:
    """获取小说名，不存在时抛出404"""
    try:
        return NovelName.get_by_id(novel_name_id)
    except NovelName.DoesNotExist:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"NovelName with id {novel_name_id} not found"
        )
    except Exception as e:
        log_error(f"获取小说名失败 (novel_name_id={novel_name_id}): {str(e)}")
        raise

def get_role_audio_or_404(role_audio_id: int) -> RoleAudio:
    """获取角色音频，不存在时抛出404"""
    try:
        return RoleAudio.get_by_id(role_audio_id)
    except RoleAudio.DoesNotExist:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"RoleAudio with id {role_audio_id} not found"
        )
    except Exception as e:
        log_error(f"获取角色音频失败 (role_audio_id={role_audio_id}): {str(e)}")
        raise
# ============ Novel CRUD API ============

@app.post("/api/novels", response_model=NovelResponse, status_code=status.HTTP_201_CREATED)
def create_novel(novel_data: NovelCreate):
    """创建小说"""
    try:
        novel = Novel(
            chapter_names=novel_data.chapter_names,
            section_data_json=novel_data.section_data_json,
            after_analysis_data_json=novel_data.after_analysis_data_json,
            novel_name=novel_data.novel_name,
            current_state=novel_data.current_state
        )
        novel.save()
        return novel
    except Exception as e:
        log_error(f"创建小说失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@app.get("/api/novels", response_model=List[NovelResponse])
def get_novels(
        skip: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=1000),
        novel_name: Optional[str] = None,
        current_state: Optional[int] = Query(None, ge=1, le=3),
        order_by_create_time_desc: bool = False
):
    """获取小说列表，支持分页和过滤"""
    query = Novel.select()
    order_by_create_time_desc = False
    # 过滤条件
    if novel_name:
        query = query.where(Novel.novel_name.contains(novel_name))

    if current_state is not None:
        query = query.where(Novel.current_state == current_state)

    # 排序
    if order_by_create_time_desc:
        query = query.order_by(Novel.create_time.desc())
    else:
        query = query.order_by(Novel.create_time.asc())

    # 分页
    query = query.offset(skip).limit(limit)

    return list(query)


@app.get("/api/novels/split-presets")
def get_novel_split_presets():
    """获取内置常用章节切分正则模板。"""
    return {"presets": BUILTIN_CHAPTER_TEMPLATES}


class SplitOverlimitRequest(BaseModel):
    mode: str = PydanticField(default="by_limit", description="by_limit、by_count 或 auto_rule")
    max_paragraphs: int = PydanticField(default=60, ge=1, le=5000)
    max_chars: int = PydanticField(default=2500, ge=0, le=500000)
    split_count: int = PydanticField(default=2, ge=2, le=50)
    dry_run: bool = False


class BatchAutoSplitRequest(BaseModel):
    novel_ids: Optional[List[int]] = None
    paragraph_limit: Optional[int] = PydanticField(default=None, ge=0)
    char_limit: Optional[int] = PydanticField(default=None, ge=0)
    novel_name: Optional[str] = None
    current_state: Optional[int] = PydanticField(default=1, ge=1, le=3)
    all_states: bool = False
    initial_cumulative_delta: int = 0
    include_state3_count: bool = True
    dry_run: bool = False


def _resolve_overlimit_query_thresholds(
    paragraph_limit: Optional[int],
    char_limit: Optional[int],
    all_states: bool,
    current_state: Optional[int],
) -> tuple:
    settings = get_settings()
    resolved_p_limit = int(settings.get("overlimit_paragraph_limit", 100)) if paragraph_limit is None else paragraph_limit
    resolved_c_limit = int(settings.get("overlimit_char_limit", 5000)) if char_limit is None else char_limit
    resolved_state = None if all_states else current_state
    return resolved_p_limit, resolved_c_limit, resolved_state


@app.get("/api/novels/overlimit")
def get_overlimit_novels(
    paragraph_limit: Optional[int] = Query(default=None, ge=0, description="段落语句数量上限，为空则读取系统配置"),
    char_limit: Optional[int] = Query(default=None, ge=0, description="文本字数上限（0表示不限制字数），为空则读取系统配置"),
    novel_name: Optional[str] = Query(default=None, description="按小说名筛选"),
    current_state: Optional[int] = Query(default=1, ge=1, le=3, description="按状态筛选（默认1待解析）"),
    all_states: bool = Query(default=False, description="是否忽略状态筛选检查全部章节"),
    after_id: int = Query(default=0, ge=0, description="游标起始 ID（仅扫描大于此 ID 的记录）"),
    batch_size: Optional[int] = Query(default=None, ge=1, le=2000, description="分批扫描每次检查条数（不传则一次扫完）"),
    include_total: bool = Query(default=True, description="是否统计总待扫条数"),
):
    """扫描段落语句数量或文本字数超出限制的小说及章节（支持按主键游标分批实时推进）。"""
    resolved_p_limit, resolved_c_limit, resolved_state = _resolve_overlimit_query_thresholds(
        paragraph_limit, char_limit, all_states, current_state
    )
    return scan_overlimit_novels(
        paragraph_limit=resolved_p_limit,
        char_limit=resolved_c_limit,
        novel_name=(novel_name or "").strip() or None,
        current_state=resolved_state,
        after_id=after_id,
        batch_size=batch_size,
        include_total=include_total,
    )


@app.post("/api/novels/overlimit/batch-auto-split")
def batch_auto_split_overlimit(request: BatchAutoSplitRequest):
    """一键批量按规则（200-330拆2条，>330按165均衡）预览或执行超限章节拆分并顺延 ID。"""
    resolved_p_limit, resolved_c_limit, resolved_state = _resolve_overlimit_query_thresholds(
        request.paragraph_limit, request.char_limit, request.all_states, request.current_state
    )
    novel_filter = (request.novel_name or "").strip() or None

    try:
        if request.dry_run:
            plan = plan_batch_auto_split(
                novel_ids=request.novel_ids,
                paragraph_limit=resolved_p_limit,
                char_limit=resolved_c_limit,
                novel_name=novel_filter,
                current_state=resolved_state,
                initial_cumulative_delta=request.initial_cumulative_delta,
                include_state3_count=request.include_state3_count,
            )
        else:
            if batch_generate_status.get("running"):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="当前正在执行后台批量生成任务，为避免章节 ID 顺延冲突，请等待任务完成后再批量拆分",
                )
            plan = execute_batch_auto_split(
                novel_ids=request.novel_ids,
                paragraph_limit=resolved_p_limit,
                char_limit=resolved_c_limit,
                novel_name=novel_filter,
                current_state=resolved_state,
            )
            log(
                f"⚡ 一键分割完成：处理 {plan['eligible_count']} 个超限章节，共拆分为 {plan['total_new_parts']} 条记录"
                f"（累计顺延 +{plan['total_shift_delta']}，跳过 {plan['skipped_count']} 章）"
            )
    except ValueError as err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(err))
    except HTTPException:
        raise
    except Exception as err:
        log_error(f"一键批量分割失败: {str(err)}")
        traceback.print_exc()
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"一键分割失败: {str(err)}")

    public_eligible = [
        {
            "original_id": item["original_id"],
            "novel_name": item["novel_name"],
            "original_chapter_names": item["original_chapter_names"],
            "original_paragraph_count": item["original_paragraph_count"],
            "original_char_count": item["original_char_count"],
            "chunk_sizes": item["chunk_sizes"],
            "final_target_ids": item["final_target_ids"],
            "shift_delta": item["shift_delta"],
            "parts_preview": item["parts_preview"],
        }
        for item in plan["eligible_items"]
    ]
    return {
        "scanned_count": plan.get("scanned_count", len(public_eligible) + plan["skipped_count"]),
        "eligible_count": plan["eligible_count"],
        "skipped_count": plan["skipped_count"],
        "total_new_parts": plan["total_new_parts"],
        "batch_shift_delta": plan.get("batch_shift_delta", plan["total_shift_delta"]),
        "total_shift_delta": plan["total_shift_delta"],
        "state3_after_count": plan["state3_after_count"],
        "eligible_items": public_eligible,
        "skipped_items": plan["skipped_items"],
    }


@app.get("/api/novels/{novel_id}", response_model=NovelResponse)
def get_novel(novel_id: int):
    """获取单个小说"""
    return get_novel_or_404(novel_id)


@app.get("/api/novels/{novel_id}/paragraphs")
def get_novel_paragraphs(novel_id: int):
    """获取单个章节的段落语句明细，用于排查超限原因。"""
    novel = get_novel_or_404(novel_id)
    lines, json_valid = parse_section_lines_from_json(novel.section_data_json)
    return {
        "id": novel.id,
        "novel_name": novel.novel_name,
        "chapter_names": novel.chapter_names,
        "current_state": novel.current_state,
        "json_valid": json_valid,
        "paragraph_count": len(lines),
        "char_count": sum_text_len(lines),
        "paragraphs": [
            {"index": idx, "text": text, "char_count": len(text)}
            for idx, text in enumerate(lines)
        ],
    }


@app.post("/api/novels/{novel_id}/split-overlimit")
def split_overlimit_novel(novel_id: int, request: SplitOverlimitRequest):
    """预览或执行超限章节拆分：插入到原 ID 位置，后续全部章节 ID 顺延后移。"""
    novel = get_novel_or_404(novel_id)

    try:
        if request.dry_run:
            plan = compute_novel_split_plan(
                novel,
                mode=request.mode,
                max_paragraphs=request.max_paragraphs,
                max_chars=request.max_chars,
                split_count=request.split_count,
            )
        else:
            if batch_generate_status.get("running"):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="当前正在执行后台批量生成任务，为避免章节 ID 顺延冲突，请等待任务完成后再拆分",
                )
            plan = execute_novel_split_with_id_shift(
                novel_id=novel_id,
                mode=request.mode,
                max_paragraphs=request.max_paragraphs,
                max_chars=request.max_chars,
                split_count=request.split_count,
            )
            log(
                f"✂️ 已拆分超限章节 ID={novel_id}《{plan['novel_name']}》为 {len(plan['parts'])} 条"
                f" (新ID={plan['inserted_ids']}, 后续 {plan['shifted_count']} 条记录ID顺延 +{plan['shift_delta']})"
            )
    except ValueError as err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(err))
    except LookupError as err:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(err))
    except HTTPException:
        raise
    except Exception as err:
        log_error(f"拆分超限章节失败 (novel_id={novel_id}): {str(err)}")
        traceback.print_exc()
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"拆分章节失败: {str(err)}")

    sanitized_parts = [
        {
            "target_id": p["target_id"],
            "chapter_names": p["chapter_names"],
            "paragraph_count": p["paragraph_count"],
            "char_count": p["char_count"],
            "first_line": p["first_line"],
            "last_line": p["last_line"],
        }
        for p in plan["parts"]
    ]
    return {**plan, "parts": sanitized_parts}


@app.put("/api/novels/{novel_id}", response_model=NovelResponse)
def update_novel(novel_id: int, novel_data: NovelUpdate):
    """更新小说"""
    novel = get_novel_or_404(novel_id)

    update_data = novel_data.dict(exclude_unset=True)
    for key, value in update_data.items():
        setattr(novel, key, value)

    novel.save()
    return novel


@app.patch("/api/novels/{novel_id}", response_model=NovelResponse)
def partial_update_novel(novel_id: int, novel_data: NovelUpdate):
    """部分更新小说"""
    return update_novel(novel_id, novel_data)


@app.delete("/api/novels/{novel_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_novel(novel_id: int):
    """删除小说"""
    novel = get_novel_or_404(novel_id)
    novel.delete_instance()
    return None


@app.delete("/api/novels/by-name/{novel_name}")
def delete_novel_by_name(novel_name: str):
    """删除小说及其所有相关数据（novel_names、novels、roles表）"""
    try:
        # 开始事务
        db.begin()

        deleted_data = purge_novel_records(novel_name)
        print(f"删除了 {deleted_data['roles']} 条角色数据、{deleted_data['novels']} 条章节数据、{deleted_data['novel_names']} 条小说名记录")
        log(f"删除了 {deleted_data['roles']} 条角色数据、{deleted_data['novels']} 条章节数据、{deleted_data['novel_names']} 条小说名记录")

        # 提交事务
        db.commit()

        print(f"成功删除小说 {novel_name} 的所有相关数据")
        log(f"成功删除小说 {novel_name} 的所有相关数据")
        return {
            "message": "删除成功",
            "deleted_data": deleted_data,
        }
    except Exception as e:
        # 回滚事务
        db.rollback()
        log_error(f"删除小说 {novel_name} 相关数据失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"删除小说相关数据失败: {str(e)}"
        )


@app.get("/api/novels/{novel_id}/state")
def get_novel_state(novel_id: int):
    """获取小说的详细状态信息"""
    novel = get_novel_or_404(novel_id)

    state_info = {
        "id": novel.id,
        "novel_name": novel.novel_name,
        "chapter_names": novel.chapter_names,
        "current_state": novel.current_state,
        "current_state_name": {
            1: "已分片待解析",
            2: "已解析待合成",
            3: "已合成语音"
        }.get(novel.current_state, "未知"),
        "create_time": novel.create_time,
        "section_data_length": len(novel.section_data_json) if novel.section_data_json else 0,
        "after_analysis_length": len(novel.after_analysis_data_json) if novel.after_analysis_data_json else 0
    }

    return {
        "message": "状态信息获取成功",
        "data": state_info
    }


class BatchUpdateStateRequest(BaseModel):
    novel_ids: List[int]
    new_state: int


@app.post("/api/novels/batch-update-state")
def batch_update_novels_state(request: BatchUpdateStateRequest):
    """批量更新小说状态"""
    try:
        novel_ids = request.novel_ids
        new_state = request.new_state

        # 查询选中的小说
        novels = Novel.select().where(Novel.id.in_(novel_ids))
        novels_list = list(novels)

        if not novels_list:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="未找到指定的小说"
            )

        # 检查所有小说的状态是否相同
        current_states = set(novel.current_state for novel in novels_list)
        if len(current_states) != 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="所选小说的状态不同，无法批量修改"
            )

        current_state = novels_list[0].current_state

        # 如果状态是1，不允许修改
        if current_state == 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="状态为1（已分片待解析）的小说不允许修改状态"
            )

        # 验证新状态是否有效（不能改为1）
        if new_state == 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="不允许将状态修改为1（已分片待解析）"
            )

        # 开始事务
        db.begin()

        updated_count = 0
        for novel in novels_list:
            if new_state == 1:
                # 从2降级到1：清空解析数据
                novel.after_analysis_data_json = ""
                novel.current_state = new_state
                novel.save()
                updated_count += 1

                # 更新roles表的chapter_count
                roles = Role.select().where(Role.novel_name == novel.novel_name)
                for role in roles:
                    role.chapter_count = max(0, role.chapter_count - 1)
                    role.save()

                print(f"小说 {novel.novel_name} 状态从 {current_state} 降级到 {new_state}，chapter_count减少1")
                log(f"小说 {novel.novel_name} 状态从 {current_state} 降级到 {new_state}，chapter_count减少1")

            elif new_state == 2:
                # 从3降级到2：直接修改状态
                novel.current_state = new_state
                novel.save()
                updated_count += 1

                print(f"小说 {novel.novel_name} 状态从 {current_state} 修改为 {new_state}")
                log(f"小说 {novel.novel_name} 状态从 {current_state} 修改为 {new_state}")

            elif new_state == 3:
                # 从2升级到3：直接修改状态
                novel.current_state = new_state
                novel.save()
                updated_count += 1

                print(f"小说 {novel.novel_name} 状态从 {current_state} 修改为 {new_state}")
                log(f"小说 {novel.novel_name} 状态从 {current_state} 修改为 {new_state}")

        # 提交事务
        db.commit()

        print(f"成功批量更新 {updated_count} 条小说数据的状态")
        log(f"成功批量更新 {updated_count} 条小说数据的状态")

        return {
            "message": "批量更新成功",
            "updated_count": updated_count,
            "old_state": current_state,
            "new_state": new_state
        }

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        log_error(f"批量更新小说状态失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"批量更新小说状态失败: {str(e)}"
        )


@app.get("/api/novel/max-chapter-count")
def get_max_chapter_count(novel_name: Optional[str] = Query(default=None, description="小说名称（为空时统计全部待生成章节数）")):
    """获取指定小说或全部小说在current_state=2时的最大章节数"""
    try:
        if novel_name:
            max_count = Novel.select().where((Novel.novel_name == novel_name) & (Novel.current_state == 2)).count()
        else:
            max_count = Novel.select().where(Novel.current_state == 2).count()

        return max_count
    except Exception as e:
        print(f"获取最大章节数失败: {e}")
        log(f"获取最大章节数失败: {e}")
        log_error(f"获取最大章节数失败: {str(e)}")
        return 0


@app.get("/api/novel/pending-parse-count")
def get_pending_parse_count(novel_name: Optional[str] = Query(default=None, description="小说名称（为空时统计全部待解析章节数）")):
    """获取指定小说或全部小说在current_state=1（待解析）时的章节数"""
    try:
        if novel_name:
            count = Novel.select().where((Novel.novel_name == novel_name) & (Novel.current_state == 1)).count()
        else:
            count = Novel.select().where(Novel.current_state == 1).count()

        return count
    except Exception as e:
        print(f"获取待解析章节数失败: {e}")
        log(f"获取待解析章节数失败: {e}")
        log_error(f"获取待解析章节数失败: {str(e)}")
        return 0


def _normalize_ordered_novel_names(raw_names: Optional[List[str]]) -> List[str]:
    """清洗并去重顺序小说列表，同时保留原有顺序。"""
    ordered: List[str] = []
    seen = set()
    for raw in raw_names or []:
        cleaned = (raw or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)
    return ordered


def _query_pending_chapters_for_stage(stage_novel_name: Optional[str], limit_count: int) -> List[Novel]:
    """按创建时间与ID升序查询某个阶段待生成的章节。"""
    query = Novel.select().where(Novel.current_state == 2)
    if stage_novel_name is not None:
        query = query.where(Novel.novel_name == stage_novel_name)
    return list(query.order_by(Novel.create_time.asc(), Novel.id.asc()).limit(limit_count))


async def _send_batch_ws_log(message: str) -> None:
    """仅推送日志到 WebSocket 前端（由调用方自行落盘和打印，避免重复记录）。"""
    try:
        await manager.send_message(message + "\n")
    except Exception as e:
        print(f"发送日志到前端失败: {e}")
        log(f"发送日志到前端失败: {e}")
        log_error(f"发送日志到前端失败: {str(e)}")


async def _log_batch_message(message: str) -> None:
    """统一输出到控制台、日志文件与 WebSocket 前端。"""
    print(message)
    log(message)
    await _send_batch_ws_log(message)


async def _run_batch_generate_background(
    stages: List[dict],
    mode_label: str,
    ordered_novel_names: List[str],
    target_novel_name: Optional[str],
    chapter_count: int,
    thread_count: int,
    auto_shutdown: bool,
) -> None:
    """后台顺序执行各小说的多线程音频生成任务。"""
    global server
    total_success = 0
    total_fail = 0
    max_active_models = 0
    remaining_quota = chapter_count
    cached_server = None
    cached_role_list = None
    was_cancelled = False
    aborted = False

    try:
        await _log_batch_message("=" * 60)
        await _log_batch_message("🎯 后台批量生成任务开始")
        await _log_batch_message(f"📖 生成模式: {mode_label}")
        if ordered_novel_names:
            seq_preview = " -> ".join(f"{idx}.《{name}》" for idx, name in enumerate(ordered_novel_names, 1))
            await _log_batch_message(f"📚 顺序小说队列: {seq_preview}")
        await _log_batch_message(f"📑 章节配额: {chapter_count}")
        await _log_batch_message(f"🧵 线程数: {thread_count}")
        await _log_batch_message(f"🔌 完成后自动关机: {auto_shutdown}")
        await _log_batch_message("=" * 60)

        async def on_chapter_done(result, novel):
            if result.get("success"):
                novel.current_state = 3
                novel.save()
                batch_generate_status["success_count"] += 1
            else:
                batch_generate_status["fail_count"] += 1
            batch_generate_status["completed_chapters"] += 1

        total_stages = len(stages)
        for stage_idx, stage in enumerate(stages, 1):
            if remaining_quota <= 0:
                await _log_batch_message(f"⏹️ 总章节配额 ({chapter_count} 章) 已用完，后续小说不再生成")
                break

            stage_novel_name = stage["novel_name"]
            stage_label = stage["label"]
            batch_generate_status["current_novel"] = stage_label
            batch_generate_status["current_novel_index"] = stage_idx

            novel_list = _query_pending_chapters_for_stage(stage_novel_name, remaining_quota)
            stage_count = len(novel_list)

            if stage_count == 0:
                if total_stages > 1:
                    await _log_batch_message(
                        f"⏭️ [顺序队列 {stage_idx}/{total_stages}] 小说《{stage_label}》当前没有待生成章节，跳过"
                    )
                else:
                    await _log_batch_message("⚠️ 没有找到待生成的章节，任务结束")
                continue

            current_server = server if server != "" else None
            if current_server is not None:
                if current_server is not cached_server:
                    await _log_batch_message("🎭 正在加载角色音频列表...")
                    cached_role_list = await load_role_audio(stage_novel_name or "", current_server)
                    cached_server = current_server
                    await _log_batch_message(f"🎭 角色音频列表加载完成，共 {len(cached_role_list)} 个角色")
            else:
                cached_server = None
                cached_role_list = None

            if total_stages > 1:
                await _log_batch_message(
                    f"📘 [顺序队列 {stage_idx}/{total_stages}] 开始多线程生成小说: 《{stage_label}》"
                    f" | 待生成 {stage_count} 章 | 并发模型数 {min(max(1, thread_count), stage_count)}"
                )
            else:
                await _log_batch_message(
                    f"🎬 开始多模型并发生成音频任务 | 模式: {mode_label} | 章节数: {stage_count}"
                    f" | 并发模型数: {min(max(1, thread_count), stage_count)}"
                )

            novel_items = [
                {"novel": novel, "index": idx, "total": stage_count}
                for idx, novel in enumerate(novel_list, 1)
            ]

            summary = await run_multithread_chapters(
                novel_items=novel_items,
                novel_name=stage_novel_name or "",
                thread_count=thread_count,
                base_server=current_server,
                base_role_list=cached_role_list,
                parse_chapter_fn=lambda n: parse_novel_data_bind_role_audio(
                    n.section_data_json,
                    n.after_analysis_data_json,
                    n.novel_name,
                ),
                on_log=_send_batch_ws_log,
                on_chapter_done=on_chapter_done,
            )

            s_count = summary["success_count"]
            f_count = summary["fail_count"]
            processed_stage = s_count + f_count
            total_success += s_count
            total_fail += f_count
            max_active_models = max(max_active_models, summary.get("active_models", 0))
            remaining_quota -= processed_stage

            if total_stages > 1:
                await _log_batch_message(
                    f"✅ [顺序队列 {stage_idx}/{total_stages}] 小说《{stage_label}》生成完成: "
                    f"成功 {s_count} 章, 失败 {f_count} 章"
                )

            if summary.get("aborted"):
                aborted = True
                await _log_batch_message("🛑 检测到并发引擎因致命错误或资源不足提前中止，停止继续执行后续小说")
                break

        total_processed = total_success + total_fail
        await _log_batch_message("=" * 60)
        await _log_batch_message("🏁 所有后台批量生成任务执行完成")
        await _log_batch_message(f"📊 执行结果统计: 成功 {total_success} 章, 失败 {total_fail} 章, 总计 {total_processed} 章")
        await _log_batch_message("=" * 60)

        if auto_shutdown:
            if aborted:
                await _log_batch_message("⚠️ 任务因致命错误提前中止，跳过自动关机")
            elif total_processed > 0:
                if ordered_novel_names:
                    shutdown_desc = f"按顺序批量生成 {len(ordered_novel_names)} 本小说"
                elif target_novel_name is None:
                    shutdown_desc = "按导入顺序批量音频生成"
                else:
                    shutdown_desc = f"小说《{target_novel_name}》批量音频生成"
                schedule_system_shutdown(
                    delay_seconds=60,
                    reason=f"{shutdown_desc}已完成，系统将在60秒后自动关机",
                )
            else:
                log("⏭️ 无待生成章节，跳过自动关机")

    except asyncio.CancelledError:
        was_cancelled = True
        await _log_batch_message("⚠️ 后台批量生成任务已取消")
        raise
    except Exception as e:
        log_error(f"❌ 后台批量生成小说时出错: {str(e)}")
        traceback.print_exc()
        await _log_batch_message(f"❌ 后台批量生成小说时出错: {str(e)}")
    finally:
        batch_generate_status["running"] = False
        batch_generate_status["current_novel"] = ""
        batch_generate_status["current_novel_index"] = 0
        if not was_cancelled:
            log("🎉 批量生成后台执行器退出")


@app.get("/api/novels/batch-generate/status")
async def get_batch_generate_status():
    """获取当前后台批量生成任务状态。"""
    mt_status = get_multithread_generate_task_status()
    return {
        **batch_generate_status,
        "scheduler_running": bool(mt_status.get("running")),
        "scheduler_job_id": mt_status.get("current_job_id"),
        "status": "success",
    }


@app.post("/api/novels/batch-generate")
async def batch_generate_novel(
    novel_name: Optional[str] = Query(default=None, description="小说名称（为空或开启generate_all时按导入顺序批量生成）"),
    novel_names: Optional[List[str]] = Query(default=None, description="按顺序生成的小说名称列表"),
    chapter_count: int = Query(..., ge=1, description="章节数"),
    thread_count: int = Query(default=2, ge=1, description="线程数"),
    generate_all: bool = Query(default=False, description="是否按导入顺序批量生成"),
    auto_shutdown: bool = Query(default=False, description="任务完成后是否自动关机"),
    payload: Optional[BatchGenerateRequest] = Body(default=None),
):
    """批量生成小说音频 - 后台多线程队列模式

    支持三种模式：
    1. 按顺序生成多本小说（传入 novel_names，依次对每本小说多线程生成，前一本完成后再生成下一本）
    2. 指定单本小说（传入 novel_name）
    3. 按导入顺序批量生成（generate_all=True 或所有小说参数为空）
    """
    global batch_generate_task

    raw_novel_names = (payload.novel_names if payload and payload.novel_names is not None else None)
    if raw_novel_names is None:
        raw_novel_names = novel_names
    ordered_novel_names = _normalize_ordered_novel_names(raw_novel_names)

    if generate_all and ordered_novel_names:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="按导入顺序批量生成与按顺序生成指定小说不能同时启用",
        )

    is_sequential = len(ordered_novel_names) > 0
    target_novel_name = None if (generate_all or is_sequential or not (novel_name or "").strip()) else novel_name.strip()

    if is_sequential:
        mode = "sequential"
        mode_label = f"按顺序生成小说（共 {len(ordered_novel_names)} 本）"
        stages = [{"novel_name": name, "label": name} for name in ordered_novel_names]
    elif target_novel_name is not None:
        mode = "single"
        mode_label = f"指定小说: {target_novel_name}"
        stages = [{"novel_name": target_novel_name, "label": target_novel_name}]
    else:
        mode = "all"
        mode_label = "按导入顺序批量生成（按创建时间升序）"
        stages = [{"novel_name": None, "label": "按导入顺序全部小说"}]

    async with batch_generate_lock:
        mt_status = get_multithread_generate_task_status()
        if batch_generate_status["running"] or mt_status.get("running"):
            return {
                "message": "已有音频生成任务正在后台运行，请等待当前任务完成后再试",
                "novel_name": target_novel_name or "",
                "novel_names": ordered_novel_names,
                "sequential_mode": is_sequential,
                "generate_all": mode == "all",
                "chapter_count": 0,
                "auto_shutdown": auto_shutdown,
                "shutdown_triggered": False,
                "status": "warning",
            }

        if is_sequential:
            total_pending = sum(
                Novel.select().where((Novel.novel_name == name) & (Novel.current_state == 2)).count()
                for name in ordered_novel_names
            )
        elif target_novel_name is not None:
            total_pending = Novel.select().where(
                (Novel.novel_name == target_novel_name) & (Novel.current_state == 2)
            ).count()
        else:
            total_pending = Novel.select().where(Novel.current_state == 2).count()

        if total_pending == 0:
            log("⚠️ 没有找到待生成的章节，任务结束")
            if auto_shutdown:
                log("⏭️ 无待生成章节，跳过自动关机")
            return {
                "message": "没有找到待生成的章节",
                "novel_name": target_novel_name or "",
                "novel_names": ordered_novel_names,
                "sequential_mode": is_sequential,
                "generate_all": mode == "all",
                "chapter_count": 0,
                "auto_shutdown": auto_shutdown,
                "shutdown_triggered": False,
                "status": "warning",
            }

        planned_chapters = min(chapter_count, total_pending)
        batch_generate_status.update({
            "running": True,
            "mode": mode,
            "novel_names": list(ordered_novel_names),
            "current_novel": stages[0]["label"] if stages else "",
            "current_novel_index": 0,
            "total_novels": len(stages),
            "completed_chapters": 0,
            "total_chapters": planned_chapters,
            "success_count": 0,
            "fail_count": 0,
        })

        batch_generate_task = asyncio.create_task(
            _run_batch_generate_background(
                stages=stages,
                mode_label=mode_label,
                ordered_novel_names=ordered_novel_names,
                target_novel_name=target_novel_name,
                chapter_count=chapter_count,
                thread_count=thread_count,
                auto_shutdown=auto_shutdown,
            )
        )

    return {
        "message": "批量生成任务已提交，正在后台执行",
        "novel_name": target_novel_name or "",
        "novel_names": ordered_novel_names,
        "sequential_mode": is_sequential,
        "generate_all": mode == "all",
        "chapter_count": planned_chapters,
        "thread_count": thread_count,
        "auto_shutdown": auto_shutdown,
        "shutdown_triggered": False,
        "status": "success",
    }


# ============ Role CRUD API ============

@app.post("/api/roles", response_model=RoleResponse, status_code=status.HTTP_201_CREATED)
def create_role(role_data: RoleCreate):
    """创建角色"""
    try:
        # 检查角色名在同一个小说中是否已存在
        if Role.select().where(
                (Role.novel_name == role_data.novel_name) &
                (Role.role_name == role_data.role_name)
        ).exists():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Role {role_data.role_name} already exists in novel {role_data.novel_name}"
            )

        role = Role(**role_data.dict())
        role.save()
        return role
    except HTTPException:
        raise
    except Exception as e:
        log_error(f"创建角色失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@app.get("/api/roles", response_model=List[RoleResponse])
def get_roles(
        skip: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=1000),
        novel_name: Optional[str] = None,
        role_name: Optional[str] = None,
        gender: Optional[str] = Query(None, max_length=2),
        is_bind: Optional[bool] = None
):
    """获取角色列表，支持分页和过滤，按出场率降序排序"""
    query = Role.select()

    # 过滤条件
    if novel_name:
        query = query.where(Role.novel_name.contains(novel_name))

    if role_name:
        query = query.where(Role.role_name.contains(role_name))

    if gender:
        query = query.where(Role.gender == gender)

    if is_bind is not None:
        query = query.where(Role.is_bind == is_bind)

    # 按出场率降序排序
    query = query.order_by(Role.presence_rate.desc())

    # 分页
    query = query.offset(skip).limit(limit)

    return list(query)


@app.get("/api/roles/{role_id}", response_model=RoleResponse)
def get_role(role_id: int):
    """获取单个角色"""
    return get_role_or_404(role_id)


@app.put("/api/roles/{role_id}", response_model=RoleResponse)
def update_role(role_id: int, role_data: RoleUpdate):
    """更新角色"""
    role = get_role_or_404(role_id)

    update_data = role_data.dict(exclude_unset=True)

    # 如果更新角色名，检查唯一性
    if 'role_name' in update_data and 'novel_name' in update_data:
        if Role.select().where(
                (Role.novel_name == update_data.get('novel_name', role.novel_name)) &
                (Role.role_name == update_data['role_name']) &
                (Role.id != role_id)
        ).exists():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Role name already exists in this novel"
            )

    for key, value in update_data.items():
        setattr(role, key, value)

    role.save()
    return role


@app.patch("/api/roles/{role_id}", response_model=RoleResponse)
def partial_update_role(role_id: int, role_data: RoleUpdate):
    """部分更新角色"""
    return update_role(role_id, role_data)


@app.delete("/api/roles/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_role(role_id: int):
    """删除角色"""
    role = get_role_or_404(role_id)
    role.delete_instance()
    return None


# ============ NovelName CRUD API ============

@app.post("/api/novel-names", response_model=NovelNameResponse, status_code=status.HTTP_201_CREATED)
def create_novel_name(novel_name_data: NovelNameCreate):
    """创建小说名"""
    try:
        # 检查小说名是否已存在
        if NovelName.select().where(NovelName.novel_name == novel_name_data.novel_name).exists():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Novel name {novel_name_data.novel_name} already exists"
            )

        novel_name = NovelName(**novel_name_data.dict())
        novel_name.save()
        return novel_name
    except HTTPException:
        raise
    except Exception as e:
        log_error(f"创建小说名失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@app.get("/api/novel-names", response_model=PaginatedNovelNameResponse)
def get_novel_names(
        skip: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=1000),
        novel_name: Optional[str] = None
):
    """获取小说名列表，支持分页和过滤"""
    query = NovelName.select()

    if novel_name:
        query = query.where(NovelName.novel_name.contains(novel_name))

    # 获取总数
    total = query.count()

    # 获取分页数据
    query = query.order_by(NovelName.create_time.desc())
    query = query.offset(skip).limit(limit)

    return {"items": list(query), "total": total}


@app.get("/api/novel-names/{novel_name_id}", response_model=NovelNameResponse)
def get_novel_name(novel_name_id: int):
    """获取单个小说名"""
    return get_novel_name_or_404(novel_name_id)


@app.get("/api/novel/chapter-stats")
def get_novel_chapter_stats():
    """获取小说章节统计数据

    返回每个小说的：
    - 小说名
    - 数据库储存的章节数 = 按创建时间降序的第一条小说id - 按创建时间升序的第一条小说id + 1
    - 最后一章的章节名 = 按创建时间降序的第一条小说的chapter_names
    """
    try:
        stats = []
        
        novel_names = NovelName.select()
        
        for name_obj in novel_names:
            novel_name = name_obj.novel_name
            
            novels = Novel.select().where(Novel.novel_name == novel_name)
            
            if novels.count() == 0:
                continue
            
            first_novel = novels.order_by(Novel.create_time.asc()).first()
            last_novel = novels.order_by(Novel.create_time.desc()).first()
            
            if first_novel and last_novel:
                stored_chapter_count = last_novel.id - first_novel.id + 1
                last_chapter_name = last_novel.chapter_names if last_novel.chapter_names else "无"
                
                stats.append({
                    "novel_name": novel_name,
                    "stored_chapter_count": stored_chapter_count,
                    "last_chapter_name": last_chapter_name
                })
        
        return {
            "status": "success",
            "data": stats
        }
    except Exception as e:
        log_error(f"获取小说章节统计数据失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取小说章节统计数据失败: {str(e)}"
        )


@app.put("/api/novel-names/{novel_name_id}", response_model=NovelNameResponse)
def update_novel_name(novel_name_id: int, novel_name_data: NovelNameUpdate):
    """更新小说名"""
    novel_name = get_novel_name_or_404(novel_name_id)

    if novel_name_data.novel_name:
        # 检查新名字是否已被使用
        if NovelName.select().where(
                (NovelName.novel_name == novel_name_data.novel_name) &
                (NovelName.id != novel_name_id)
        ).exists():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Novel name already exists"
            )
        novel_name.novel_name = novel_name_data.novel_name
        novel_name.save()

    return novel_name


@app.delete("/api/novel-names/{novel_name_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_novel_name(novel_name_id: int):
    """删除小说名"""
    novel_name = get_novel_name_or_404(novel_name_id)
    novel_name.delete_instance()
    return None


# ============ RoleAudio CRUD API ============

@app.post("/api/role-audios", response_model=RoleAudioResponse, status_code=status.HTTP_201_CREATED)
def create_role_audio(role_audio_data: RoleAudioCreate):
    """创建角色音频"""
    try:
        # 检查角色名是否已存在
        if RoleAudio.select().where(RoleAudio.role_name == role_audio_data.role_name).exists():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Role audio for {role_audio_data.role_name} already exists"
            )

        role_audio = RoleAudio(**role_audio_data.dict())
        role_audio.save()
        return role_audio
    except HTTPException:
        raise
    except Exception as e:
        log_error(f"创建角色音频失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@app.get("/api/role-audios", response_model=PaginatedRoleAudioResponse)
def get_role_audios(
        skip: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=1000),
        role_name: Optional[str] = None,
        gender: Optional[str] = Query(None, max_length=2),
        min_citation_count: Optional[int] = Query(None, ge=0)
):
    """获取角色音频列表，支持分页和过滤"""
    query = RoleAudio.select()

    if role_name:
        query = query.where(RoleAudio.role_name.contains(role_name))

    if gender:
        query = query.where(RoleAudio.gender == gender)

    if min_citation_count is not None:
        query = query.where(RoleAudio.citation_count >= min_citation_count)

    # 获取总数
    total = query.count()

    # 获取分页数据
    query = query.order_by(RoleAudio.create_time.desc())
    query = query.offset(skip).limit(limit)

    return {"items": list(query), "total": total}


@app.get("/api/role-audios/{role_audio_id}", response_model=RoleAudioResponse)
def get_role_audio(role_audio_id: int):
    """获取单个角色音频"""
    return get_role_audio_or_404(role_audio_id)


@app.put("/api/role-audios/{role_audio_id}", response_model=RoleAudioResponse)
def update_role_audio(role_audio_id: int, role_audio_data: RoleAudioUpdate):
    """更新角色音频"""
    role_audio = get_role_audio_or_404(role_audio_id)

    update_data = role_audio_data.dict(exclude_unset=True)

    # 如果更新角色名，检查唯一性
    if 'role_name' in update_data:
        if RoleAudio.select().where(
                (RoleAudio.role_name == update_data['role_name']) &
                (RoleAudio.id != role_audio_id)
        ).exists():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Role name already exists"
            )

    for key, value in update_data.items():
        setattr(role_audio, key, value)

    role_audio.save()
    return role_audio


@app.patch("/api/role-audios/{role_audio_id}", response_model=RoleAudioResponse)
def partial_update_role_audio(role_audio_id: int, role_audio_data: RoleAudioUpdate):
    """部分更新角色音频"""
    return update_role_audio(role_audio_id, role_audio_data)


@app.delete("/api/role-audios/{role_audio_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_role_audio(role_audio_id: int):
    """删除角色音频"""
    role_audio = get_role_audio_or_404(role_audio_id)
    role_audio.delete_instance()
    return None


# ============ 音频文件服务 API ============

@app.get("/api/audio/{file_path:path}")
def get_audio_file(file_path: str):
    """获取本地音频文件

    功能说明：
    - 接收前端传来的文件路径参数
    - 从本地文件系统读取音频文件
    - 返回音频文件流供前端播放
    """
    import os
    from urllib.parse import unquote

    try:
        # URL解码，恢复被编码的路径（处理中文和特殊字符）
        file_path = unquote(file_path)

        # 标准化路径，处理Windows和Unix风格
        file_path = file_path.replace('/', '\\')

        # 检查文件是否存在
        if not os.path.exists(file_path):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"音频文件不存在: {file_path}"
            )

        # 检查是否为文件
        if not os.path.isfile(file_path):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="路径不是文件"
            )

        # 获取文件扩展名
        ext = os.path.splitext(file_path)[1].lower()

        # 支持的音频格式
        supported_formats = ['.wav', '.mp3', '.ogg', '.flac', '.m4a', '.aac']

        if ext not in supported_formats:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"不支持的音频格式: {ext}"
            )

        # 根据文件扩展名设置Content-Type
        mime_types = {
            '.wav': 'audio/wav',
            '.mp3': 'audio/mpeg',
            '.ogg': 'audio/ogg',
            '.flac': 'audio/flac',
            '.m4a': 'audio/mp4',
            '.aac': 'audio/aac'
        }

        # 使用FileResponse直接返回文件
        from fastapi.responses import FileResponse
        return FileResponse(
            path=file_path,
            media_type=mime_types.get(ext, 'application/octet-stream'),
            filename=os.path.basename(file_path)
        )

    except HTTPException:
        raise
    except Exception as e:
        log_error(f"读取音频文件失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"读取音频文件失败: {str(e)}"
        )


# ============ 高级查询和统计 API ============

@app.get("/api/statistics/novels-summary")
def get_novels_summary():
    """获取小说统计摘要"""

    total_novels = Novel.select().count()
    by_state = {}
    for state in [1, 2, 3]:
        count = Novel.select().where(Novel.current_state == state).count()
        state_name = {1: "已分片待解析", 2: "已解析待合成", 3: "已合成语音"}[state]
        by_state[state_name] = count

    return {
        "total_novels": total_novels,
        "by_state": by_state
    }


@app.get("/api/statistics/roles-summary")
def get_roles_summary():
    """获取角色统计摘要"""

    total_roles = Role.select().count()
    bound_roles = Role.select().where(Role.is_bind == True).count()
    unbound_roles = total_roles - bound_roles

    # 按性别统计
    gender_stats = {}
    for gender in ['男', '女']:
        count = Role.select().where(Role.gender == gender).count()
        gender_stats[gender] = count

    return {
        "total_roles": total_roles,
        "bound_roles": bound_roles,
        "unbound_roles": unbound_roles,
        "gender_distribution": gender_stats
    }


@app.get("/api/stats/overview")
def get_stats_overview():
    """获取全局统计概览"""
    total_novels = Novel.select().count()
    total_roles = Role.select().count()
    total_audios = RoleAudio.select().count()

    # Calculate total chapters: sum of (comma count + 1) for each novel
    novels = Novel.select()
    total_chapters = sum(
        (novel.chapter_names.count(',') + 1) if novel.chapter_names else 0
        for novel in novels
    )

    avg_chapters = total_chapters / total_novels if total_novels > 0 else 0
    return {
        "total_novels": total_novels,
        "total_chapters": total_chapters,
        "avg_chapters_per_novel": round(avg_chapters, 2),
        "total_roles": total_roles,
        "total_audios": total_audios
    }


@app.get("/api/stats/pending")
def get_stats_pending():
    """获取待处理统计"""
    # Count novels that haven't been parsed yet (state = 1)
    unparsed_novels = Novel.select().where(Novel.current_state == 1).count()

    # Count chapters not yet synthesized: novels in state 1 or 2
    ungenerated_chapters = Novel.select().where(
        (Novel.current_state == 1) | (Novel.current_state == 2)
    ).count()

    return {
        "unparsed_novels": unparsed_novels,
        "ungenerated_chapters": ungenerated_chapters
    }


@app.get("/api/stats/novels")
def get_stats_novels():
    """获取每本小说的统计信息"""
    try:
        novels = Novel.select()
        result = []
        state_name_map = {1: "已分片待解析", 2: "已解析待合成", 3: "已合成语音"}

        for novel in novels:
            # 计算章节数：按逗号分隔 chapter_names
            chapter_count = 0
            if novel.chapter_names:
                chapter_count = len([ch for ch in novel.chapter_names.split(',') if ch.strip()])

            # 计算角色数：该小说名下的角色总数
            role_count = Role.select().where(Role.novel_name == novel.novel_name).count()

            result.append({
                "id": novel.id,
                "novel_name": novel.novel_name,
                "chapter_count": chapter_count,
                "role_count": role_count,
                "current_state": novel.current_state,
                "state_name": state_name_map.get(novel.current_state, "未知")
            })

        return {"novels": result}
    except Exception as e:
        log_error(f"获取小说统计失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取小说统计失败: {str(e)}"
        )


@app.get("/api/stats/roles/top")
def get_stats_top_roles(limit: int = Query(50, ge=1, le=100, description="返回的角色数量")):
    """获取热门角色列表，按引用次数降序排序"""
    try:
        roles = Role.select().order_by(Role.role_count.desc()).limit(limit)
        result = []
        for role in roles:
            result.append({
                "id": role.id,
                "role_name": role.role_name,
                "novel_name": role.novel_name,
                "role_count": role.role_count,
                "gender": role.gender,
                "is_bind": role.is_bind,
                "presence_rate": role.presence_rate
            })
        return {"roles": result}
    except Exception as e:
        log_error(f"获取热门角色失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取热门角色失败: {str(e)}"
        )


@app.get("/api/novels/{novel_id}/roles")
def get_novel_roles(novel_id: int):
    """获取指定小说的所有角色"""
    novel = get_novel_or_404(novel_id)
    roles = Role.select().where(Role.novel_name == novel.novel_name)
    return list(roles)


@app.post("/api/roles/{role_id}/bind-audio")
def bind_role_audio(role_id: int, request: dict):
    """为角色绑定音频"""
    from pydantic import BaseModel

    class BindAudioRequest(BaseModel):
        audio_name: str

    # 验证请求体
    try:
        bind_request = BindAudioRequest(**request)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请求体格式错误，需要包含 audio_name 字段"
        )

    role = get_role_or_404(role_id)
    audio_name = bind_request.audio_name

    # 检查音频是否存在
    try:
        audio = RoleAudio.get(RoleAudio.role_name == audio_name)
    except RoleAudio.DoesNotExist:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Audio {audio_name} not found"
        )
    except Exception as e:
        log_error(f"查询角色音频失败: {str(e)}")
        raise

    # 更新角色的绑定信息
    role.is_bind = True
    role.bind_audio_name = audio_name
    role.save()

    # 增加音频的引用计数
    audio.citation_count += 1
    audio.save()

    return {"message": f"Role {role.role_name} bound to audio {audio_name}"}


# ============ 批量操作 API ============

@app.post("/api/novels/bulk", response_model=List[NovelResponse])
def create_novels_bulk(novels_data: List[NovelCreate]):
    """批量创建小说"""
    created_novels = []

    with db.atomic():
        for novel_data in novels_data:
            novel = Novel(**novel_data.dict())
            novel.save()
            created_novels.append(novel)

    return created_novels


@app.post("/api/roles/bulk", response_model=List[RoleResponse])
def create_roles_bulk(roles_data: List[RoleCreate]):
    """批量创建角色"""
    created_roles = []

    with db.atomic():
        for role_data in roles_data:
            # 检查唯一性
            if not Role.select().where(
                    (Role.novel_name == role_data.novel_name) &
                    (Role.role_name == role_data.role_name)
            ).exists():
                role = Role(**role_data.dict())
                role.save()
                created_roles.append(role)

    return created_roles


@app.get("/api/role-audio/unbound", response_model=List[RoleAudioWithBindResponse])
def get_unbound_role_audios(novel_name: str = Query(..., description="小说名称")):
    """
    获取用于角色绑定音频下拉框的音频角色列表

    功能说明：
    1. 获取全部音频角色（RoleAudio 表中所有记录）
    2. 关联查询当前小说中已绑定到该音频的小说角色名（Role.bind_audio_name -> role_name）
    3. 标注每个音频角色在当前小说中是否已绑定小说角色以及对应的小说角色名
    4. 排序：未绑定小说角色的音频在前，已绑定小说角色的音频在后；组内按音频角色创建时间倒序
    """
    # 查询当前小说中所有已绑定音频的角色，构建 bind_audio_name -> role_name 的映射
    bind_map: dict = {}
    for role in Role.select(Role.bind_audio_name, Role.role_name).where(
        Role.novel_name == novel_name,
        Role.bind_audio_name.is_null(False)
    ):
        if role.bind_audio_name:
            bind_map[role.bind_audio_name] = role.role_name

    # 获取全部音频角色，按创建时间倒序（用于组内稳定排序）
    all_audios = list(RoleAudio.select().order_by(RoleAudio.create_time.desc()))

    # 组装结果
    result = []
    for audio in all_audios:
        bound_novel_role_name = bind_map.get(audio.role_name)
        result.append(RoleAudioWithBindResponse(
            id=audio.id,
            role_name=audio.role_name,
            audio_path=audio.audio_path,
            gender=audio.gender,
            audio_text=audio.audio_text,
            citation_count=audio.citation_count or 0,
            audio_uri=audio.audio_uri,
            create_time=audio.create_time,
            bound_novel_role_name=bound_novel_role_name,
            is_bound_in_novel=bound_novel_role_name is not None,
        ))

    # 稳定排序：未绑定小说角色的音频在前（False < True），组内保持创建时间倒序
    result.sort(key=lambda x: x.is_bound_in_novel)

    return result


def _prepare_novel_split_from_upload(
    file: UploadFile,
    novel_name: Optional[str],
    regex_pattern: Optional[str],
    merge_short_chapters: bool,
) -> dict:
    """读取上传的小说文本并按指定正则与合并策略完成切分。"""
    filename = file.filename or "untitled.txt"
    content = file.file.read()
    text_content, encoding = decode_novel_bytes(content)
    resolved_name = (novel_name or "").strip() or Path(filename).stem
    exists_in_db = NovelName.get_or_none(NovelName.novel_name == resolved_name) is not None
    lines = text_content.splitlines()

    split_res = split_chapters_by_regex(lines, regex_pattern)
    chapters = split_res["chapters"]
    sections = build_novel_sections(chapters, merge_short_chapters=merge_short_chapters)
    return {
        "filename": filename,
        "novel_name": resolved_name,
        "encoding": encoding,
        "exists_in_db": exists_in_db,
        "content_length": len(text_content),
        "chapters": chapters,
        "ignored_prefix_lines": split_res["ignored_prefix_lines"],
        "sections": sections,
    }


@app.post("/api/novels/preview-split")
def preview_novel_split(
    file: UploadFile,
    novel_name: str = Form(default=""),
    regex_pattern: str = Form(default=""),
    merge_short_chapters: bool = Form(default=True),
    preview_chapter_index: int = Form(default=0),
):
    """按自定义正则切分小说并返回章节列表与单章正文预览（不写入数据库）。"""
    filename = file.filename or "untitled.txt"
    try:
        prepared = _prepare_novel_split_from_upload(
            file=file,
            novel_name=novel_name,
            regex_pattern=regex_pattern,
            merge_short_chapters=merge_short_chapters,
        )
    except ValueError as regex_err:
        resolved_name = (novel_name or "").strip() or Path(filename).stem
        exists_in_db = NovelName.get_or_none(NovelName.novel_name == resolved_name) is not None
        return {
            "filename": filename,
            "novel_name": resolved_name,
            "encoding": "",
            "exists_in_db": exists_in_db,
            "regex_valid": False,
            "regex_error": str(regex_err),
            "total_chapters": 0,
            "section_count": 0,
            "total_chars": 0,
            "ignored_prefix_count": 0,
            "ignored_prefix_sample": "",
            "chapters": [],
            "sections_preview": [],
            "selected_chapter": None,
        }

    chapters = prepared["chapters"]
    sections = prepared["sections"]
    ignored_prefix_lines = prepared["ignored_prefix_lines"]

    chapters_preview = [
        {
            "index": idx,
            "title": ch[0],
            "char_count": sum_text_len(ch),
            "line_count": max(0, len(ch) - 1),
            "snippet": "".join(ch[1:4])[:120],
        }
        for idx, ch in enumerate(chapters)
    ]

    sections_preview = [
        {
            "index": idx,
            "chapter_names": sec["chapter_names"],
            "chapter_count": sec["chapter_count"],
            "char_count": sec["char_count"],
        }
        for idx, sec in enumerate(sections)
    ]

    selected_chapter = None
    if chapters:
        safe_idx = max(0, min(preview_chapter_index, len(chapters) - 1))
        chosen = chapters[safe_idx]
        selected_chapter = {
            "index": safe_idx,
            "title": chosen[0],
            "char_count": sum_text_len(chosen),
            "paragraphs": chosen[1:],
        }

    return {
        "filename": prepared["filename"],
        "novel_name": prepared["novel_name"],
        "encoding": prepared["encoding"],
        "exists_in_db": prepared["exists_in_db"],
        "regex_valid": True,
        "regex_error": "",
        "total_chapters": len(chapters),
        "section_count": len(sections),
        "total_chars": prepared["content_length"],
        "ignored_prefix_count": len(ignored_prefix_lines),
        "ignored_prefix_sample": "".join(ignored_prefix_lines[:3])[:120],
        "chapters": chapters_preview,
        "sections_preview": sections_preview,
        "selected_chapter": selected_chapter,
    }


@app.post("/api/novels/custom-import")
def custom_import_novel(
    file: UploadFile,
    novel_name: str = Form(default=""),
    regex_pattern: str = Form(default=""),
    merge_short_chapters: bool = Form(default=True),
    overwrite: bool = Form(default=False),
):
    """按单本书的自定义正则与合并策略导入数据库，支持同名跳过或覆盖重导。"""
    filename = file.filename or "untitled.txt"
    try:
        prepared = _prepare_novel_split_from_upload(
            file=file,
            novel_name=novel_name,
            regex_pattern=regex_pattern,
            merge_short_chapters=merge_short_chapters,
        )
    except ValueError as regex_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(regex_err),
        )

    resolved_name = prepared["novel_name"]
    if not resolved_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="小说名不能为空",
        )

    if prepared["exists_in_db"] and not overwrite:
        return {
            "status": "existed",
            "filename": filename,
            "novel_name": resolved_name,
            "chapter_count": len(prepared["chapters"]),
            "section_count": len(prepared["sections"]),
            "overwritten": False,
            "message": f"小说《{resolved_name}》已存在于数据库，已跳过",
        }

    sections = prepared["sections"]
    if not sections:
        return {
            "status": "empty",
            "filename": filename,
            "novel_name": resolved_name,
            "chapter_count": 0,
            "section_count": 0,
            "overwritten": False,
            "message": f"《{resolved_name}》未匹配到任何章节标题，已跳过导入（未修改现有数据）",
        }

    try:
        save_res = save_novel_sections_to_db(resolved_name, sections, overwrite=bool(prepared["exists_in_db"] and overwrite))
        action_text = "覆盖重导" if (prepared["exists_in_db"] and overwrite) else "导入"
        msg = f"成功{action_text}《{resolved_name}》：切出 {len(prepared['chapters'])} 章，写入 {save_res['section_count']} 条记录"
        print(msg)
        log(msg)
        return {
            "status": "success",
            "filename": filename,
            "novel_name": resolved_name,
            "chapter_count": len(prepared["chapters"]),
            "section_count": save_res["section_count"],
            "overwritten": bool(prepared["exists_in_db"] and overwrite),
            "message": msg,
        }
    except Exception as e:
        log_error(f"自定义导入小说《{resolved_name}》失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"导入失败: {str(e)}",
        )


@app.post("/api/novels/upload-batch")
def upload_novels_batch(files: List[UploadFile]):
    """批量上传小说文本文件

    接收多个txt文件，循环打印文件名和内容
    此处添加后续处理逻辑
    检查每个小说名是否已存在于数据库中
    """
    results = []
    existed_novels = []

    for file in files:
        filename = file.filename
        try:
            content = file.file.read()
            text_content, _ = decode_novel_bytes(content)
            content_list = text_content.splitlines()
            novel_name = Path(filename).stem

            # 检查小说名是否已存在于数据库
            existing_novel = NovelName.get_or_none(NovelName.novel_name == novel_name)

            if existing_novel:
                # 小说名已存在，跳过处理
                print(f"⚠️ 跳过文件 {filename}: 小说名 '{novel_name}' 已存在于数据库")
                log(f"⚠️ 跳过文件 {filename}: 小说名 '{novel_name}' 已存在于数据库")
                existed_novels.append(novel_name)
                results.append({
                    "filename": filename,
                    "novel_name": novel_name,
                    "content_length": len(text_content),
                    "status": "existed"
                })
                continue

            # 打印文件名和内容信息
            print(f"文件名: {filename}")
            log(f"文件名: {filename}")
            print(f"内容长度: {len(text_content)} 字符")
            log(f"内容长度: {len(text_content)} 字符")
            print("-" * 50)
            log("-" * 50)

            # 调用split_novel_text_by_content_list函数处理上传的文件
            ok = split_novel_text_by_content_list(content_list, novel_name)
            if not ok:
                results.append({
                    "filename": filename,
                    "novel_name": novel_name,
                    "status": "error",
                    "error": "未匹配到任何章节标题"
                })
                continue

            results.append({
                "filename": filename,
                "novel_name": novel_name,
                "content_length": len(text_content),
                "status": "success"
            })
        except Exception as e:
            print(f"处理文件 {filename} 时出错: {str(e)}")
            log(f"处理文件 {filename} 时出错: {str(e)}")
            log_error(f"处理文件 {filename} 时出错: {str(e)}")
            traceback.print_exc()
            results.append({
                "filename": filename,
                "status": "error",
                "error": str(e)
            })

    # 统计处理结果
    success_count = sum(1 for r in results if r["status"] == "success")
    existed_count = len(existed_novels)
    error_count = sum(1 for r in results if r["status"] == "error")

    message = f"成功上传 {success_count} 个文件"
    if existed_count > 0:
        message += f"，跳过 {existed_count} 个已存在的小说"
    if error_count > 0:
        message += f"，{error_count} 个文件处理失败"

    print(message)
    log(message)

    return {
        "message": message,
        "success_count": success_count,
        "existed_count": existed_count,
        "existed_novels": existed_novels,
        "error_count": error_count,
        "files": results
    }


@app.post("/api/role-audios/refresh-batch")
def refresh_role_audios_batch():
    """批量刷新角色音频

    此处添加后续处理逻辑
    用于重新扫描音频文件夹、更新数据库等操作
    """
    # 修改这里：添加后续处理逻辑
    # 例如：
    # - 扫描音频文件夹
    # - 更新音频引用计数
    # - 清理无效的音频记录
    # - 等等...
    update_audio_role()
    return {
        "message": "批量刷新角色音频功能已触发",
        "status": "success"
    }


# ============ WebSocket连接管理 ============
import asyncio

class ConnectionManager:
    """WebSocket连接管理器"""
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def send_message(self, message: str):
        """发送消息到所有连接的客户端"""
        disconnected = []
        for connection in self.active_connections:
            try:
                await connection.send_text(message)
            except Exception as e:
                print(f"发送消息失败: {e}")
                log(f"发送消息失败: {e}")
                log_error(f"发送消息失败: {str(e)}")
                disconnected.append(connection)

        # 清理断开的连接
        for conn in disconnected:
            self.disconnect(conn)

manager = ConnectionManager()


@app.websocket("/ws/logs")
async def websocket_endpoint(websocket: WebSocket):
    """WebSocket端点，用于实时传输日志，支持心跳保持连接"""
    await manager.connect(websocket)
    try:
        while True:
            try:
                # 使用超时机制，定期发送心跳
                data = await asyncio.wait_for(
                    websocket.receive_text(),
                    timeout=30.0  # 30秒超时
                )
                if data == "ping":
                    await websocket.send_text("pong")
                elif data == "heartbeat":
                    await websocket.send_text("heartbeat_ack")
            except asyncio.TimeoutError:
                # 发送心跳包保持连接
                try:
                    await websocket.send_text("[HEARTBEAT]\n")
                except:
                    break
    except Exception as e:
        print(f"WebSocket连接异常: {e}")
        log(f"WebSocket连接异常: {e}")
        log_error(f"WebSocket连接异常: {str(e)}")
    finally:
        manager.disconnect(websocket)


@app.post("/api/novels/batch-analyze")
async def batch_analyze_novel(
    novel_name: Optional[str] = Query(default=None, description="小说名称（为空或开启parse_all时按导入顺序全部解析）"),
    thread_count: int = Query(..., ge=1, description="线程数（无上限）"),
    chapter_count: int = Query(..., ge=1, description="章节数"),
    parse_all: bool = Query(default=False, description="是否按导入顺序全部解析"),
    auto_shutdown: bool = Query(default=False, description="任务完成后是否自动关机"),
    auto_switch_on_429: bool = Query(default=False, description="遇到 429 用量超限时是否自动切换后续及重试请求到下一个模型"),
):
    """批量解析小说

    参数：
    - novel_name: 小说名称（为空或 parse_all=True 时按导入顺序全部解析）
    - thread_count: 线程数
    - chapter_count: 章节数
    - parse_all: 是否按导入顺序全部解析
    - auto_shutdown: 完成后是否自动关机

    功能：
    1. 接收参数并打印
    2. 实时发送日志到前端
    """
    target_novel_name = None if (parse_all or not novel_name) else novel_name
    mode_label = "按导入顺序全部解析（按创建时间升序）" if target_novel_name is None else f"指定小说: {target_novel_name}"

    # 打印接收到的参数
    print(f"=" * 50)
    log(f"=" * 50)
    print(f"开始批量解析小说")
    log(f"开始批量解析小说")
    print(f"解析模式: {mode_label}")
    log(f"解析模式: {mode_label}")
    print(f"线程数: {thread_count}")
    log(f"线程数: {thread_count}")
    print(f"章节数: {chapter_count}")
    log(f"章节数: {chapter_count}")
    print(f"完成后自动关机: {auto_shutdown}")
    log(f"完成后自动关机: {auto_shutdown}")
    print(f"429用量超限自动切换模型: {auto_switch_on_429}")
    log(f"429用量超限自动切换模型: {auto_switch_on_429}")
    print(f"=" * 50)
    log(f"=" * 50)

    # 记住 429 自动切换开关状态，方便下次弹窗默认沿用
    try:
        save_settings(SettingsRequest(batch_parse_auto_switch_429=bool(auto_switch_on_429)))
    except Exception:
        pass

    # 定义日志回调函数，用于将日志发送到前端
    async def log_to_frontend(message):
        """将日志消息发送到WebSocket前端"""
        try:
            await manager.send_message(message + "\n")
        except Exception as e:
            print(f"发送日志到前端失败: {e}")
            log(f"发送日志到前端失败: {e}")
            log_error(f"发送日志到前端失败: {str(e)}")

    # 调用async_parse_text函数，传递参数和日志回调
    parse_summary = await async_parse_text(
        novel_name=target_novel_name,
        chapter_count=chapter_count,
        thread_count=thread_count,
        log_callback=log_to_frontend,
        auto_switch_on_429=auto_switch_on_429,
    )

    print(f"解析完成")
    log(f"解析完成")
    await manager.send_message(f"解析完成\n")

    shutdown_info = {"triggered": False}
    if auto_shutdown:
        if parse_summary and parse_summary.get("cancelled"):
            log("⚠️ 批量解析已取消，跳过自动关机")
        elif not parse_summary or parse_summary.get("total", 0) == 0:
            log("⏭️ 无待解析章节，跳过自动关机")
        else:
            shutdown_info = schedule_system_shutdown(
                delay_seconds=60,
                reason="批量小说解析任务已完成，系统将在60秒后自动关机",
            )

    return {
        "message": "批量解析任务已提交",
        "novel_name": target_novel_name or "",
        "parse_all": target_novel_name is None,
        "thread_count": thread_count,
        "chapter_count": chapter_count,
        "auto_shutdown": auto_shutdown,
        "auto_switch_on_429": auto_switch_on_429,
        "rate_limit_exhausted": bool((parse_summary or {}).get("rate_limit_exhausted")),
        "final_model": (parse_summary or {}).get("final_model", ""),
        "shutdown_triggered": bool(shutdown_info.get("triggered")),
        "status": "success"
    }


@app.get("/api/novel/names")
def get_novel_names_list():
    """获取所有小说名称列表，用于下拉选择"""
    novels = Novel.select(Novel.novel_name).distinct()
    return [novel.novel_name for novel in novels]
    # return {"novel_names": ""}



# ============ 设置管理 API ============
import os

CONFIG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config')
CONFIG_FILE = os.path.join(CONFIG_DIR, 'lively_config.json')


class SettingsRequest(BaseModel):
    """设置请求模型"""
    database_name: Optional[str] = None
    max_section_length: Optional[int] = None
    is_opencode_go: Optional[bool] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model_name: Optional[str] = None
    content_filter_retry_models: Optional[str] = None
    rate_limit_retry_models: Optional[str] = None
    batch_parse_auto_switch_429: Optional[bool] = None
    max_token: Optional[int] = None
    preload_role_count: Optional[int] = None
    bind_audio_presence_rate: Optional[float] = None
    rtf_threshold: Optional[float] = None
    watchdog_auto_recovery: Optional[bool] = None
    watchdog_reload_wait_seconds: Optional[int] = None
    watchdog_resume_wait_seconds: Optional[int] = None
    watchdog_log_check_lines: Optional[int] = None
    inference_steps: Optional[int] = None
    speech_speed: Optional[float] = None
    overlimit_paragraph_limit: Optional[int] = None
    overlimit_char_limit: Optional[int] = None


def get_default_settings() -> dict:
    """获取默认设置"""
    return {
        "database_name": "novels.db",
        "max_section_length": 3000,
        "is_opencode_go": False,
        "api_key": "",
        "base_url": "https://api.openai.com/v1",
        "model_name": "gpt-3.5-turbo",
        "content_filter_retry_models": "",
        "rate_limit_retry_models": "",
        "batch_parse_auto_switch_429": False,
        "max_token": 2000,
        "preload_role_count": 5,
        "bind_audio_presence_rate": 0.4,
        "rtf_threshold": 0.8,
        "watchdog_auto_recovery": True,
        "watchdog_reload_wait_seconds": 60,
        "watchdog_resume_wait_seconds": 120,
        "watchdog_log_check_lines": 10,
        "inference_steps": 6,
        "speech_speed": 0.9,
        "overlimit_paragraph_limit": 100,
        "overlimit_char_limit": 5000,
    }


@app.get("/api/settings")
def get_settings():
    """获取系统设置"""
    from utils.config import OPENCODE_GO_BASE_URL, OPENCODE_GO_CONTENT_FILTER_FALLBACK_MODELS

    defaults = get_default_settings()
    extra = {
        "opencode_go_base_url": OPENCODE_GO_BASE_URL,
        "default_content_filter_retry_models": ", ".join(OPENCODE_GO_CONTENT_FILTER_FALLBACK_MODELS),
    }
    if not os.path.exists(CONFIG_FILE):
        return {**defaults, **extra}

    try:
        with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
            loaded = json.load(f)
        return {**defaults, **loaded, **extra}
    except Exception as e:
        print(f"读取配置文件失败: {e}")
        log(f"读取配置文件失败: {e}")
        log_error(f"读取配置文件失败: {str(e)}")
        return {**defaults, **extra}


@app.post("/api/settings")
def save_settings(settings: SettingsRequest):
    """保存系统设置"""
    try:
        if not os.path.exists(CONFIG_DIR):
            os.makedirs(CONFIG_DIR)

        settings_dict = settings.dict(exclude_none=True)

        existing_settings = {}
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                    existing_settings = json.load(f)
            except Exception as e:
                log_error(f"读取配置文件失败: {str(e)}")
                existing_settings = {}

        existing_settings.update(settings_dict)

        # 检查看门狗自动恢复设置是否被关闭
        if 'watchdog_auto_recovery' in settings_dict and settings_dict['watchdog_auto_recovery'] is False:
            # 删除所有看门狗任务记录
            from bean import beans
            WatchdogTask = beans.WatchdogTask
            db = get_db()
            with db.atomic():
                deleted = WatchdogTask.delete().execute()
            log(f"看门狗自动恢复已关闭，删除了 {deleted} 条任务记录")

        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(existing_settings, f, ensure_ascii=False, indent=4)

        return {
            "message": "设置保存成功",
            "settings": existing_settings
        }
    except Exception as e:
        log_error(f"保存设置失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"保存设置失败: {str(e)}"
        )

#============== 定时任务管理API ===============
class ScheduledParseJob(BaseModel):
    job_id: str
    cron: str
    novel_name: Optional[str] = None  # 全部解析模式时可为空
    chapter_count: int
    thread_count: int
    auto_shutdown: bool = False

class ScheduledGenerateJob(BaseModel):
    job_id: str
    cron: str
    novel_name: Optional[str] = None
    chapter_count: int
    generate_all: bool = False
    auto_shutdown: bool = False

class ScheduledMultithreadGenerateJob(BaseModel):
    job_id: str
    cron: str
    novel_name: Optional[str] = None
    chapter_count: int
    thread_count: int
    generate_all: bool = False
    auto_shutdown: bool = False

@app.post("/api/scheduled-tasks/parse")
async def create_scheduled_parse_job(job: ScheduledParseJob):
    """创建定时解析任务"""
    try:
        success = add_parse_job(
            job_id=job.job_id,
            cron=job.cron,
            novel_name=job.novel_name,
            chapter_count=job.chapter_count,
            thread_count=job.thread_count,
            auto_shutdown=job.auto_shutdown
        )

        if success:
            return {
                "message": "定时解析任务创建成功",
                "job_id": job.job_id,
                "auto_shutdown": job.auto_shutdown,
                "status": "success"
            }
        else:
            return {
                "message": "定时解析任务创建失败",
                "status": "failed"
            }
    except Exception as e:
        log_error(f"创建定时解析任务失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"创建定时任务失败: {str(e)}"
        )

@app.post("/api/scheduled-tasks/generate")
async def create_scheduled_generate_job(job: ScheduledGenerateJob):
    """创建定时生成音频任务"""
    try:
        success = add_generate_job(
            job_id=job.job_id,
            cron=job.cron,
            novel_name=job.novel_name or "",
            chapter_count=job.chapter_count,
            auto_shutdown=job.auto_shutdown,
            generate_all=job.generate_all
        )

        if success:
            return {
                "message": "定时生成任务创建成功",
                "job_id": job.job_id,
                "generate_all": job.generate_all,
                "auto_shutdown": job.auto_shutdown,
                "status": "success"
            }
        else:
            return {
                "message": "定时生成任务创建失败",
                "status": "failed"
            }
    except Exception as e:
        log_error(f"创建定时生成任务失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"创建定时任务失败: {str(e)}"
        )

@app.post("/api/scheduled-tasks/multithread-generate")
async def create_scheduled_multithread_generate_job(job: ScheduledMultithreadGenerateJob):
    """创建定时多线程生成音频任务"""
    try:
        success = add_multithread_generate_job(
            job_id=job.job_id,
            cron=job.cron,
            novel_name=job.novel_name or "",
            chapter_count=job.chapter_count,
            thread_count=job.thread_count,
            auto_shutdown=job.auto_shutdown,
            generate_all=job.generate_all
        )

        if success:
            return {
                "message": "定时多线程生成音频任务创建成功",
                "job_id": job.job_id,
                "generate_all": job.generate_all,
                "auto_shutdown": job.auto_shutdown,
                "status": "success"
            }
        else:
            return {
                "message": "定时多线程生成音频任务创建失败",
                "status": "failed"
            }
    except Exception as e:
        log_error(f"创建定时多线程生成音频任务失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"创建定时任务失败: {str(e)}"
        )

class ScheduledWatchdogJob(BaseModel):
    job_id: str
    cron: str
    novel_name: Optional[str] = None
    chapter_count: int
    thread_count: int
    generate_all: bool = False
    auto_shutdown: bool = False

@app.post("/api/scheduled-tasks/watchdog")
async def create_scheduled_watchdog_job(job: ScheduledWatchdogJob):
    """创建看门狗任务"""
    try:
        success = add_watchdog_job(
            job_id=job.job_id,
            cron=job.cron,
            novel_name=job.novel_name or "",
            chapter_count=job.chapter_count,
            thread_count=job.thread_count,
            auto_shutdown=job.auto_shutdown,
            generate_all=job.generate_all
        )

        if success:
            return {
                "message": "看门狗任务创建成功",
                "job_id": job.job_id,
                "generate_all": job.generate_all,
                "auto_shutdown": job.auto_shutdown,
                "status": "success"
            }
        else:
            return {
                "message": "看门狗任务创建失败",
                "status": "failed"
            }
    except Exception as e:
        log_error(f"创建看门狗任务失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"创建定时任务失败: {str(e)}"
        )

@app.delete("/api/scheduled-tasks/{job_id}")
async def delete_scheduled_job(job_id: str):
    """删除定时任务"""
    try:
        success = remove_job(job_id)

        if success:
            return {
                "message": "定时任务删除成功",
                "job_id": job_id,
                "status": "success"
            }
        else:
            return {
                "message": "定时任务删除失败",
                "status": "failed"
            }
    except Exception as e:
        log_error(f"删除定时任务失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"删除定时任务失败: {str(e)}"
        )

@app.get("/api/scheduled-tasks")
async def list_scheduled_tasks():
    """获取所有定时任务"""
    try:
        jobs = get_all_jobs()
        return {
            "jobs": jobs,
            "status": "success"
        }
    except Exception as e:
        log_error(f"获取定时任务列表失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取定时任务列表失败: {str(e)}"
        )

@app.get("/api/scheduled-tasks/status/parse")
async def get_parse_task_running_status():
    """获取解析任务运行状态"""
    try:
        status = get_parse_task_status()
        return status
    except Exception as e:
        log_error(f"获取解析任务状态失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取任务状态失败: {str(e)}"
        )

@app.get("/api/scheduled-tasks/status/generate")
async def get_generate_task_running_status():
    """获取生成任务运行状态"""
    try:
        status = get_generate_task_status()
        return status
    except Exception as e:
        log_error(f"获取生成任务状态失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取任务状态失败: {str(e)}"
        )

@app.get("/api/scheduled-tasks/status/multithread-generate")
async def get_multithread_generate_task_running_status():
    """获取多线程生成任务运行状态"""
    try:
        status = get_multithread_generate_task_status()
        return status
    except Exception as e:
        log_error(f"获取多线程生成任务状态失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取任务状态失败: {str(e)}"
        )

@app.get("/api/scheduled-tasks/status/watchdog")
async def get_watchdog_task_running_status():
    """获取看门狗任务运行状态"""
    try:
        status = get_watchdog_task_status()
        return status
    except Exception as e:
        log_error(f"获取看门狗任务状态失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取任务状态失败: {str(e)}"
        )

@app.get("/api/scheduled-tasks/details")
async def get_scheduled_tasks_details():
    """获取所有任务的详细信息"""
    try:
        details = get_all_task_details()
        return {
            "tasks": details,
            "status": "success"
        }
    except Exception as e:
        log_error(f"获取所有任务详情失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取任务详情失败: {str(e)}"
        )

@app.get("/api/scheduled-tasks/details/{job_id}")
async def get_scheduled_task_detail(job_id: str):
    """获取指定任务的详细信息"""
    try:
        detail = get_task_details(job_id)
        if detail is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"任务 {job_id} 不存在"
            )
        return detail
    except HTTPException:
        raise
    except Exception as e:
        log_error(f"获取任务详情失败 (job_id={job_id}): {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取任务详情失败: {str(e)}"
        )

@app.get("/api/scheduled-tasks/logs")
async def get_scheduled_tasks_logs(limit: int = 100):
    """获取任务执行日志"""
    try:
        logs = get_task_logs(limit)
        return {
            "logs": logs,
            "count": len(logs),
            "status": "success"
        }
    except Exception as e:
        log_error(f"获取任务日志失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取日志失败: {str(e)}"
        )

@app.delete("/api/scheduled-tasks/logs")
async def clear_scheduled_tasks_logs():
    """清空任务执行日志"""
    try:
        clear_task_logs()
        return {
            "message": "日志已清空",
            "status": "success"
        }
    except Exception as e:
        log_error(f"清空任务日志失败: {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"清空日志失败: {str(e)}"
        )

@app.get("/api/novel/max-chapters")
async def get_max_chapters(
    novel_name: Optional[str] = Query(default=None, description="小说名称（为空时统计全部小说）"),
    current_state: int = Query(..., description="章节状态"),
):
    """获取指定小说或全部小说在指定状态下的最大章节数"""
    try:
        if novel_name:
            count = Novel.select().where(
                Novel.novel_name == novel_name,
                Novel.current_state == current_state
            ).count()
        else:
            count = Novel.select().where(
                Novel.current_state == current_state
            ).count()

        return {
            "novel_name": novel_name or "",
            "current_state": current_state,
            "max_chapters": count
        }
    except Exception as e:
        log_error(f"获取最大章节数失败 (novel_name={novel_name}, current_state={current_state}): {str(e)}")
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取最大章节数失败: {str(e)}"
        )
#============== 定时任务管理API结束 ===============
# ============ TTS 模型控制接口 ============
@app.get("/api/system/shutdown-status")
async def api_get_shutdown_status():
    """获取当前系统自动关机倒计时状态"""
    status_data = get_shutdown_status()
    return {
        **status_data,
        "status": "success"
    }


@app.post("/api/system/shutdown/confirm")
async def api_confirm_immediate_shutdown():
    """确认立即关机"""
    res = confirm_immediate_shutdown()
    if not res.get("triggered"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=res.get("message") or "立即关机失败"
        )
    return {
        **res,
        "status": "success"
    }


@app.post("/api/system/shutdown/cancel")
async def api_cancel_system_shutdown():
    """取消自动关机"""
    res = cancel_system_shutdown()
    if not res.get("cancelled"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=res.get("message") or "取消自动关机失败"
        )
    return {
        **res,
        "status": "success"
    }


@app.get("/api/tts/status")
async def get_tts_status():
    """返回TTS模型状态"""
    return {
        "loaded": server != "",
        "model_name": "LuxTTS-ONNX (DirectML)",
        "status": "loaded" if server != "" else "stopped"
    }

@app.get("/api/tts/gpu-info")
async def get_tts_gpu_info(
    thread_count: Optional[int] = Query(default=None, ge=1, le=32, description="预计并发线程数（模型数）"),
    chapter_count: Optional[int] = Query(default=None, ge=0, description="待生成章节数（可选）"),
):
    """返回GPU硬件信息及多线程并发时的预计GPU显存占用与使用率。"""
    model_loaded = server != ""
    if thread_count is None:
        return await asyncio.to_thread(get_gpu_resource_profile, model_loaded)
    return await asyncio.to_thread(estimate_gpu_resources, thread_count, chapter_count, model_loaded)
@app.post("/api/tts/load")
async def load_tts_model():
    """加载TTS模型"""
    global server
    async with model_lock:
        if server != "":
            return {"success": True, "message": "模型已在运行", "status": "loaded"}
        try:
            # 运行阻塞模型加载在独立线程中，避免阻塞事件循环
            server = await asyncio.to_thread(create_luxtts_model)
            set_server_instance(server)
            return {"success": True, "message": "模型加载完成", "status": "loaded"}
        except Exception as e:
            log_error(f"模型加载失败: {e}")
            traceback.print_exc()
            return {"success": False, "message": f"模型加载失败: {str(e)}", "status": "stopped"}

@app.post("/api/tts/stop")
async def stop_tts_model():
    """停止TTS模型"""
    global server
    async with model_lock:
        if server == "":
            return {"success": True, "message": "模型已停止", "status": "stopped"}
        try:
            close_luxtts_model(server)
            server = ""
            clear_server_instance()
            return {"success": True, "message": "模型已停止，GPU内存已释放", "status": "stopped"}
        except Exception as e:
            log_error(f"模型停止失败: {e}")
            traceback.print_exc()
            return {"success": False, "message": f"模型停止失败: {str(e)}", "status": "loaded"}

#============== 前端静态页面 =============== #移动这里
# 配置 CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 生产环境应该指定具体域名
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# 挂载静态文件目录
app.mount("/assets", StaticFiles(directory="admin/dist/assets"), name="assets") #移动这里
# 挂载音频文件目录（支持 WSL 和 Windows）
app.mount("/audios", StaticFiles(directory="audios"), name="audios") #移动这里

# 默认首页路由
@app.get("/") #移动这里
async def serve_index(): #移动这里
    return FileResponse("admin/dist/index.html") #移动这里

# SPA fallback 路由 - 处理 Vue Router 的所有路由
@app.get("/{path:path}") #移动这里
async def serve_spa(path: str): #移动这里
    import os #移动这里
    # 排除 API、assets 和 audios 路由 #移动这里
    if path.startswith('api/') or path.startswith('assets/') or path.startswith('audios/'): #移动这里
        raise HTTPException(status_code=404, detail="Not found") #移动这里

    # 如果是静态文件，直接返回 #移动这里
    file_path = f"admin/dist/{path}" #移动这里
    if os.path.exists(file_path) and os.path.isfile(file_path): #移动这里
        return FileResponse(file_path) #移动这里

    # 对于其他路径，返回 index.html 让 Vue Router 处理 #移动这里
    return FileResponse("admin/dist/index.html") #移动这里


#============== 前端静态页面结束 =============== #移动这里
if __name__ == '__main__':
    import uvicorn

    if __name__ == "__main__":
        uvicorn.run(
            "api:app",
            host="127.0.0.1",
            port=6888,
            reload=True,
            log_level="info"
        )
