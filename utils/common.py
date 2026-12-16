
import json
import re
import traceback
import anthropic
from pathlib import Path
from typing import Optional

config_path = Path(__file__).resolve().parent.parent / "config/lively_config.json"

_db = None

def get_db():
    global _db
    if _db is None:
        from bean.beans import get_db as _get_db
        _db = _get_db()
    return _db
db = get_db()
def get_novel_name(novel_path):

    path = Path(novel_path)
    # 获取文件名（不包含扩展名）
    return path.stem  # "三体"




def array_to_obj_list(start,array):
    obj_list = []
    index = 0
    for i in range(start,start+len(array)):
        obj = {str(i):array[index]}
        obj_list.append(obj)
        index += 1
    return obj_list

def sum_text_len(text_section):
    text_len = 0
    for text in text_section:
        text_len += len(text)
    return text_len


def split_novel_text(novel_path):
    if novel_path == "":
        return False
    source_path = novel_path

    section_re = re.compile(r'^.*[\s]*[第][0-9零一二三四五六七八九十百千万]+[章]\s*.{1,20}$')
    input_novel_text_list = open(source_path, 'r', encoding='utf-8').readlines()

    temp_max_section_text_list = []
    max_section_text_obj_list = []
    chapter_text_list = []
    i = 0

    import utils.config as config
    from bean.beans import Novel, NovelName, Role
    from logger import log as logger_log

    try:
        get_db().begin()
        novel_name = get_novel_name(novel_path)
        NovelName.create(
            novel_name=novel_name
        )
        Role.create(
            role_name="旁白",
            novel_name=novel_name,
            role_count=1,
            gender="无",
            is_bind=False,
            bind_audio_name="",
            chapter_count=0,
            presence_rate=0,
        )
        chapter_names = ""
        chapter_names_list = []
        for (index,line) in enumerate(input_novel_text_list):
            if re.match(section_re, line):
                line = re.sub(r'\s+', ' ', line)
                chapter_name = re.sub('(~+|\\*+|\\,+|\\?+|\\，+|\\?+)', '_', line)
                chapter_names_list.append(chapter_name)
                if len(chapter_text_list) == 0:
                    chapter_text_list.append(chapter_name)
                else:
                    chapter_names += f"[{chapter_name}] "
                    max_section_text_list_len = 0
                    if len(temp_max_section_text_list) != 0:
                        max_section_text_list_len = sum_text_len(temp_max_section_text_list)
                    chapter_text_list_len = sum_text_len(chapter_text_list)
                    if ((max_section_text_list_len + chapter_text_list_len) < config.load_config(config_path,"character_segmentation_size")) or max_section_text_list_len == 0:
                        temp_max_section_text_list.extend(chapter_text_list)
                        max_section_text_obj_list.extend(array_to_obj_list(len(max_section_text_obj_list), chapter_text_list))
                        chapter_text_list = []
                        chapter_text_list.append(chapter_name)
                    else:
                        print("小说章节名列表：")
                        logger_log("小说章节名列表：")
                        print(chapter_names_list)
                        logger_log(str(chapter_names_list))
                        print("小说章节名："+chapter_names)
                        logger_log("小说章节名："+chapter_names)
                        Novel.create(
                            section_data_json=json.dumps(max_section_text_obj_list,ensure_ascii=False),
                            after_analysis_data_json="",
                            novel_name=novel_name,
                            current_state=1,
                            chapter_names = chapter_names
                        )
                        chapter_names = ""
                        chapter_names_list = []
                        temp_max_section_text_list = []
                        max_section_text_obj_list = []
                        max_section_text_obj_list.extend(array_to_obj_list(len(max_section_text_obj_list), chapter_text_list))
                        temp_max_section_text_list.extend(chapter_text_list)
                        chapter_text_list = []
                        chapter_text_list.append(chapter_name)

                i+=1
            else:
                line = line.replace(' ', '').replace('\n', '').replace('\r', '').replace('\t', '')
                if line != "":
                    chapter_text_list.append(line)
                if index == len(input_novel_text_list)-1:
                    max_section_text_obj_list.extend(array_to_obj_list(len(max_section_text_obj_list), chapter_text_list))
                    Novel.create(
                        section_data_json=json.dumps(max_section_text_obj_list,ensure_ascii=False),
                        after_analysis_data_json="",
                        novel_name=novel_name,
                        current_state=1,
                        chapter_names = chapter_names
                    )
                    chapter_names = ""
                    chapter_text_list = []
                    temp_max_section_text_list = []
        db.commit()
    except Exception as e:
        print(e)
        logger_log(str(e))
        traceback.print_exc()
        db.rollback()



def model_parse(prompt):
    print(prompt)
    logger_log(prompt)

    import utils.config as config
    from logger import log as logger_log

    conn = config.resolve_llm_connection(
        {
            "is_opencode_go": bool(config.load_config(config_path, "is_opencode_go")),
            "api_key": config.load_config(config_path, "api_key"),
            "base_url": config.load_config(config_path, "base_url"),
            "model_name": config.load_config(config_path, "model_name"),
        },
        protocol="anthropic",
    )
    client_kwargs = {
        "api_key": conn["api_key"],
        "base_url": conn["base_url"],
    }
    if conn["default_headers"]:
        client_kwargs["default_headers"] = conn["default_headers"]
    client = anthropic.Anthropic(**client_kwargs)
    max_tokens = config.load_config(config_path, "max_tokens")
    if max_tokens == "":
        max_tokens = 8192
    full_response_text = ""
    with client.messages.stream(
            model=conn["model_name"],
            max_tokens=max_tokens,
            messages=[
                {"role": "user", "content": prompt}
            ],
            system="你是一位小说信息识别请，请解析我发给你的规则和json文本，只需要将json结果返回给我即可，请注意，你只需要发送纯粹的json字符串即可，不需要md格式的，我需要配合程序解析"
    ) as stream:
        for text in stream.text_stream:
            full_response_text += text
            print(text, end="", flush=True)

    return json.loads(full_response_text)


def parse_novel_text():
    """
    将分割的小说文本，加上提示词，发送给ai解析
    :return:
    """
    from bean.beans import Novel, NovelName, Role
    from logger import log as logger_log

    novel_name = NovelName.select().limit(1).get()
    novel_list = Novel.select().where(
        (Novel.novel_name == novel_name.novel_name) &
        (Novel.current_state == 1)
    ).limit(15)

    with open("../asset/prompt.txt", "r", encoding="utf-8") as file:
        prompt_text = file.read()
    novel_list = list(novel_list)
    index = 0
    while index < len(novel_list):
        try:
            new_prompt_text = prompt_text + novel_list[index].section_data_json
            parse_text_json = model_parse(new_prompt_text)

            get_db().begin()
            role_chapter_max = Role.select().where(
                Role.novel_name == novel_name.novel_name
            ).order_by(Role.create_time.asc()).limit(1).get_or_none()
            role_chapter_max_count = role_chapter_max.chapter_count
            print("查询到的最大章节次数："+str(role_chapter_max_count))
            logger_log("查询到的最大章节次数："+str(role_chapter_max_count))
            for role in parse_text_json["roleList"]:
                old_role = Role.get_or_none(
                    (Role.role_name == role["roleName"]) &
                    (Role.novel_name == novel_name.novel_name)
                )

                if not old_role:
                    temp_role = Role.create(
                        role_name=role["roleName"],
                        novel_name=novel_name.novel_name,
                        role_count=role["count"],
                        gender=role["gender"],
                        is_bind=False,
                        bind_audio_name="",
                        chapter_count=role_chapter_max_count + 1
                    )
                    print("添加的角色的章节次数："+str(temp_role.chapter_count))
                    logger_log("添加的角色的章节次数："+str(temp_role.chapter_count))
                    print(temp_role.__data__)
                    logger_log(str(temp_role.__data__))
                else:
                    old_role.role_count = old_role.role_count + role["count"]
                    old_role.chapter_count = role_chapter_max.chapter_count + 1
                    old_role.save()
                    print("保存的角色的章节次数："+str(old_role.chapter_count))
                    logger_log("保存的角色的章节次数："+str(old_role.chapter_count))
                    print(old_role.__data__)
                    logger_log(str(old_role.__data__))
            print("-----------------------------")
            logger_log("-----------------------------")
            role_chapter_max.chapter_count = role_chapter_max.chapter_count + 1
            role_chapter_max.save()

            novel_list[index].after_analysis_data_json = json.dumps(parse_text_json["sentenceList"], ensure_ascii=False)
            novel_list[index].current_state = 2
            novel_list[index].save()
            db.commit()
            index += 1
        except Exception as e:
            traceback.print_exc()
            get_db().rollback()

def split_novel_text2(novel_path):
    if novel_path == "":
        return False
    source_path = novel_path

    section_re = re.compile(r'^.*[\s]*[第][0-9零一二三四五六七八九十百千万]+[章]\s*.{1,20}$')
    input_novel_text_list = open(source_path, 'r', encoding='utf-8').readlines()

    temp_max_section_text_list = []
    max_section_text_obj_list = []
    chapter_text_list = []
    novel_name = get_novel_name(novel_path)
    chapter_names = ""
    chapter_text_array = []

    import utils.config as config
    from bean.beans import Novel, NovelName, Role
    from logger import log as logger_log

    for (index,line) in enumerate(input_novel_text_list):
        if re.match(section_re, line):
            line = re.sub(r'\s+', ' ', line)
            chapter_name = re.sub('(~+|\\*+|\\,+|\\?+|\\，+|\\?+)', '_', line)
            if len(chapter_text_list) == 0:
                chapter_text_list.append(chapter_name)
            else:
                chapter_names += f"[{chapter_name}] "
                chapter_text_array.append(chapter_text_list)
                chapter_text_list = []
                chapter_text_list.append(chapter_name)
        else:
            line = line.replace(' ', '').replace('\n', '').replace('\r', '').replace('\t', '')
            if line != "":
                chapter_text_list.append(line)
            if index == len(input_novel_text_list)-1:
                chapter_text_array.append(chapter_text_list)
                chapter_names = ""
                chapter_text_list = []
        temp_max_section_text_list = []
        chapter_names = ""
    try:
        db.begin()
        novel_name = get_novel_name(novel_path)
        NovelName.create(
            novel_name=novel_name
        )
        Role.create(
            role_name="旁白",
            novel_name=novel_name,
            role_count=1,
            gender="无",
            is_bind=False,
            bind_audio_name="",
            chapter_count=0,
            presence_rate=0,
        )
        for (i,chapter_text) in enumerate(chapter_text_array):
            if len(temp_max_section_text_list) == 0:
                temp_max_section_text_list.extend(chapter_text)
                chapter_names += f"[{chapter_text[0]}]"
                continue
            top_chapter_text_len = sum_text_len(temp_max_section_text_list)
            current_chapter_text_len = sum_text_len(chapter_text)
            character_segmentation_size = config.load_config(config_path,"character_segmentation_size")
            if  top_chapter_text_len+ current_chapter_text_len > character_segmentation_size:
                max_section_text_obj_list = array_to_obj_list(0,temp_max_section_text_list)
                Novel.create(
                    section_data_json=json.dumps(max_section_text_obj_list, ensure_ascii=False),
                    after_analysis_data_json="",
                    novel_name=novel_name,
                    current_state=1,
                    chapter_names=chapter_names
                )
                temp_max_section_text_list = []
                chapter_names = f"[{chapter_text[0]}]"
                temp_max_section_text_list.extend(chapter_text)
                if i == len(chapter_text_array) - 1:
                    print("到达最后一章节")
                    logger_log("到达最后一章节")
                    max_section_text_obj_list = array_to_obj_list(0, temp_max_section_text_list)
                    Novel.create(
                        section_data_json=json.dumps(max_section_text_obj_list, ensure_ascii=False),
                        after_analysis_data_json="",
                        novel_name=novel_name,
                        current_state=1,
                        chapter_names=chapter_names
                    )
                continue

            temp_max_section_text_list.extend(chapter_text)
            chapter_names += f" [{chapter_text[0]}]"
            if i == len(chapter_text_array) - 1:
                max_section_text_obj_list = array_to_obj_list(0, temp_max_section_text_list)
                Novel.create(
                    section_data_json=json.dumps(max_section_text_obj_list, ensure_ascii=False),
                    after_analysis_data_json="",
                    novel_name=novel_name,
                    current_state=1,
                    chapter_names=chapter_names
                )
        db.commit()
    except Exception as e:
        traceback.print_exc()
        get_db().rollback()


NOVEL_TITLE_PATTERNS = [
    r'^[　]{0,20}[\s]*[第][0-9〇零一二两三四五六七八九十百千万]+[卷章集回节]\s*.{0,20}$',
    r'^[　]{0,20}[\s]*[0-9〇零一二两三四五六七八九十百千万]+[卷章集回节]\s*.{0,20}$',
    r'^[　]{0,20}[\s]*[0-9]+[、]\s*.{0,20}$',
    r'^[　]{0,20}[\s]*[0-9]+\s+.{0,20}$',
    # 新增规则（保留上方原有规则不变）：支持“第X部 第Y集 [卷/集名] 第Z章 [标题]”（含偶发省略“章”字的“第一”）及多级“第X集/卷 ... 第Z章 ...”标题
    r'^[　]{0,20}[\s]*[第][0-9零一二两三四五六七八九十百千万]+[部篇](?:\s*[第][0-9零一二两三四五六七八九十百千万]+[卷集回节][^\r\n，。！？、“”」：；…]{0,25})?\s+[第][0-9零一二两三四五六七八九十百千万]+(?:[卷章集回节](?:\s+[^\r\n，。！？、“”」：；…]{1,25})?)?\s*\r?$',
    r'^[　]{0,20}[\s]*[第][0-9零一二两三四五六七八九十百千万]+[集卷](?:\s+[^\r\n，。！？、“”」：；…]{1,20})?\s+[第][0-9零一二两三四五六七八九十百千万]+[章节](?:\s+[^\r\n，。！？、“”」：；…]{1,25})?\s*\r?$',
    # 新增规则：支持独立成行的楔子/后记/序章/尾声
    r'^[　]{0,20}[\s]*(?:楔子|后记|序章|尾声)\s*\r?$',
    # 新增规则：支持“001诡影 一”“001觉醒”等【编号紧贴标题】的章节格式。
    # 标题区只允许中文、空格、间隔号、问号、冒号、顿号以及可选的括号补充说明（如“（谢…盟主）”），
    # 避免把正文中的“120！”“300环！！”“101看书...”等行误判为章节标题。
    r'^[0-9]{2,4}[ \t　]*[\u4e00-\u9fff][\u4e00-\u9fff \t　·？：:、]*(?:[（(][^）)\r\n]{0,80}[）)])?[ \t　]*\r?$',
]


BUILTIN_CHAPTER_TEMPLATES = [
    {
        "id": "default",
        "name": "系统通用规则（推荐）",
        "pattern": "",
        "example": "第1章 / 第一章 / 001标题 / 第1部 第1章 / 楔子",
        "description": "内置多套网文常见章节格式，留空即使用此规则",
    },
    {
        "id": "standard_chapter",
        "name": "标准“第X章/回/节”",
        "pattern": r"^[ \t　]*第[0-9〇零一二两三四五六七八九十百千万]+[章节回集卷](?:[ \t　]+.*|\s*)$",
        "example": "第一章 重生 / 第123章 决战紫禁之巅",
        "description": "匹配“第+数字+章/节/回/集/卷”开头的标题",
    },
    {
        "id": "numeric_dot",
        "name": "数字序号（如 1. / 001、）",
        "pattern": r"^[ \t　]*[0-9]{1,5}[.、 \t　]+.*$",
        "example": "1. 初入江湖 / 002、神秘任务 / 12 意外",
        "description": "匹配数字后带点、顿号或空格的章节标题",
    },
    {
        "id": "numeric_tight",
        "name": "数字紧贴标题（如 001觉醒）",
        "pattern": r"^[0-9]{1,4}[ \t　]*[\u4e00-\u9fff].{0,40}$",
        "example": "001觉醒 / 012诡影重重",
        "description": "匹配纯数字编号直接紧跟中文标题的格式",
    },
    {
        "id": "bracket_chapter",
        "name": "括号包裹（如 【第1章】/ [01]）",
        "pattern": r"^[ \t　]*[\[【]\s*(?:第[0-9〇零一二两三四五六七八九十百千万]+[章节回集卷]?|[0-9]+)[^\]】]*[\]】].*$",
        "example": "【第1章 开局】 / [001] 启程",
        "description": "匹配带中括号或六角括号的章节标题",
    },
    {
        "id": "volume_chapter",
        "name": "分部/分卷 + 分章",
        "pattern": r"^[ \t　]*第[0-9〇零一二两三四五六七八九十百千万]+[部卷集篇].*第[0-9〇零一二两三四五六七八九十百千万]+[章节回集].*$",
        "example": "第一卷 风起青萍 第一章 少年",
        "description": "匹配同时包含卷名与章名的多级标题",
    },
    {
        "id": "english_chapter",
        "name": "英文章节（Chapter X）",
        "pattern": r"^[ \t]*[Cc][Hh][Aa][Pp][Tt][Ee][Rr][ \t]+[0-9IVXivx]+(?:[.:：\-\s].*)?$",
        "example": "Chapter 1: The Beginning / CHAPTER II",
        "description": "匹配英文 Chapter 加阿拉伯或罗马数字的标题",
    },
]


def decode_novel_bytes(content: bytes) -> tuple:
    """自动识别常见编码（UTF-8 BOM / UTF-16 / UTF-8 / GB18030 / GBK）解码文本"""
    if content.startswith(b'\xef\xbb\xbf'):
        return content[3:].decode('utf-8', errors='replace'), 'utf-8-sig'
    if content.startswith((b'\xff\xfe', b'\xfe\xff')):
        return content.decode('utf-16', errors='replace'), 'utf-16'
    for enc in ('utf-8', 'gb18030', 'gbk'):
        try:
            return content.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return content.decode('utf-8', errors='ignore'), 'utf-8-ignore'


def compile_chapter_regex(regex_pattern: Optional[str] = None) -> re.Pattern:
    """编译章节切分正则表达式；为空时回退到系统内置通用规则 NOVEL_TITLE_PATTERNS"""
    raw = (regex_pattern or "").strip()
    if not raw:
        return re.compile("|".join(NOVEL_TITLE_PATTERNS), re.MULTILINE)
    try:
        return re.compile(raw, re.MULTILINE)
    except re.error as exc:
        raise ValueError(f"正则表达式语法错误: {exc}") from exc


def split_chapters_by_regex(novel_content_list: list, regex_pattern: Optional[str] = None) -> dict:
    """按正则切分章节标题与正文，自动忽略第一章之前的简介/杂文。"""
    section_re = compile_chapter_regex(regex_pattern)
    chapters = []
    current_chapter = []
    ignored_prefix_lines = []

    for index, line in enumerate(novel_content_list):
        if index == 0:
            line = line.lstrip('\ufeff')
        raw_line = line.rstrip('\r\n')

        if raw_line.strip() and re.match(section_re, raw_line):
            chapter_name = re.sub(r'(~+|\*+|,+|\?+|，+)', '_', raw_line.strip())
            if current_chapter:
                chapters.append(current_chapter)
            current_chapter = [chapter_name]
        else:
            cleaned = raw_line.replace(' ', '').replace('\n', '').replace('\r', '').replace('\t', '')
            if cleaned:
                if current_chapter:
                    current_chapter.append(cleaned)
                else:
                    ignored_prefix_lines.append(cleaned)

    if current_chapter:
        chapters.append(current_chapter)

    return {
        "chapters": chapters,
        "ignored_prefix_lines": ignored_prefix_lines,
    }


def build_novel_sections(
    chapter_text_array: list,
    merge_short_chapters: bool = True,
    max_section_length: Optional[int] = None,
) -> list:
    """将按章切分好的文本组装为入库分片（可选按系统字数上限合并过短相邻章节）。"""
    if not chapter_text_array:
        return []

    if not merge_short_chapters:
        return [
            {
                "chapter_names": f"[{ch[0]}]",
                "section_lines": list(ch),
                "chapter_count": 1,
                "char_count": sum_text_len(ch),
            }
            for ch in chapter_text_array
        ]

    import utils.config as config
    limit = max_section_length
    if limit is None:
        limit = config.load_config(config_path, "max_section_length")
    if not isinstance(limit, (int, float)) or limit <= 0:
        limit = 1500

    sections = []
    buf_lines = []
    buf_names = ""
    buf_chapter_count = 0

    for ch in chapter_text_array:
        ch_len = sum_text_len(ch)
        if not buf_lines:
            buf_lines = list(ch)
            buf_names = f"[{ch[0]}]"
            buf_chapter_count = 1
        elif sum_text_len(buf_lines) + ch_len <= limit:
            buf_lines.extend(ch)
            buf_names += f" [{ch[0]}]"
            buf_chapter_count += 1
        else:
            sections.append({
                "chapter_names": buf_names,
                "section_lines": buf_lines,
                "chapter_count": buf_chapter_count,
                "char_count": sum_text_len(buf_lines),
            })
            buf_lines = list(ch)
            buf_names = f"[{ch[0]}]"
            buf_chapter_count = 1

    if buf_lines:
        sections.append({
            "chapter_names": buf_names,
            "section_lines": buf_lines,
            "chapter_count": buf_chapter_count,
            "char_count": sum_text_len(buf_lines),
        })

    return sections


def purge_novel_records(novel_name: str) -> dict:
    """删除指定小说名对应的 Role、Novel、NovelName 数据（由调用方管理事务）。"""
    from bean.beans import Novel, NovelName, Role
    roles_deleted = Role.delete().where(Role.novel_name == novel_name).execute()
    novels_deleted = Novel.delete().where(Novel.novel_name == novel_name).execute()
    novel_names_deleted = NovelName.delete().where(NovelName.novel_name == novel_name).execute()
    return {
        "roles": roles_deleted,
        "novels": novels_deleted,
        "novel_names": novel_names_deleted,
    }


def parse_section_lines_from_json(section_data_json: Optional[str]) -> tuple:
    """安全解析 Novel.section_data_json 为文本行列表，返回 (lines, json_valid)。"""
    raw = (section_data_json or "").strip()
    if not raw:
        return [], True
    try:
        data = json.loads(raw)
    except Exception:
        return [], False
    if not isinstance(data, list):
        return [], False
    lines = []
    for item in data:
        if isinstance(item, dict):
            val = next(iter(item.values()), "")
            lines.append("" if val is None else str(val))
        else:
            lines.append("" if item is None else str(item))
    return lines, True


def scan_overlimit_novels(
    paragraph_limit: int = 100,
    char_limit: int = 5000,
    novel_name: Optional[str] = None,
    current_state: Optional[int] = 1,
    after_id: int = 0,
    batch_size: Optional[int] = None,
    include_total: bool = True,
) -> dict:
    """扫描数据库中段落语句数或字数超出指定限制的章节；支持传入 after_id + batch_size 分批游标扫描。"""
    from bean.beans import Novel

    base_query = Novel.select()
    if novel_name:
        base_query = base_query.where(Novel.novel_name == novel_name)
    if current_state is not None:
        base_query = base_query.where(Novel.current_state == current_state)

    total_matching = base_query.count() if include_total else None

    row_query = base_query
    if after_id and int(after_id) > 0:
        row_query = row_query.where(Novel.id > int(after_id))
    row_query = row_query.order_by(Novel.id.asc())

    has_more = False
    if batch_size is not None and int(batch_size) > 0:
        limit_n = int(batch_size)
        fetched = list(row_query.limit(limit_n + 1))
        has_more = len(fetched) > limit_n
        rows = fetched[:limit_n]
    else:
        rows = list(row_query)

    p_limit = max(0, int(paragraph_limit or 0))
    c_limit = max(0, int(char_limit or 0))

    items = []
    summary_map = {}
    total_scanned = 0
    last_id = int(after_id or 0)
    last_novel_name = ""
    last_chapter_names = ""

    for n in rows:
        total_scanned += 1
        last_id = n.id
        last_novel_name = n.novel_name or ""
        last_chapter_names = n.chapter_names or ""

        lines, json_valid = parse_section_lines_from_json(n.section_data_json)
        p_count = len(lines)
        c_count = sum(len(x) for x in lines)

        reasons = []
        if not json_valid:
            reasons.append("分片JSON格式损坏")
        if p_limit > 0 and p_count > p_limit:
            reasons.append(f"段落语句超限 ({p_count} > {p_limit})")
        if c_limit > 0 and c_count > c_limit:
            reasons.append(f"文本字数超限 ({c_count} > {c_limit})")

        if not reasons:
            continue

        create_time_str = n.create_time.isoformat() if hasattr(n.create_time, "isoformat") else str(n.create_time or "")
        items.append({
            "id": n.id,
            "novel_name": n.novel_name,
            "chapter_names": n.chapter_names,
            "current_state": n.current_state,
            "create_time": create_time_str,
            "paragraph_count": p_count,
            "char_count": c_count,
            "paragraph_excess": max(0, p_count - p_limit) if (json_valid and p_limit > 0) else 0,
            "char_excess": max(0, c_count - c_limit) if (json_valid and c_limit > 0) else 0,
            "json_valid": json_valid,
            "reasons": reasons,
            "can_split": json_valid and p_count >= 2,
        })

        entry = summary_map.get(n.novel_name)
        if entry is None:
            entry = {
                "novel_name": n.novel_name,
                "overlimit_count": 0,
                "max_paragraph_count": 0,
                "max_char_count": 0,
                "overlimit_ids": [],
            }
            summary_map[n.novel_name] = entry
        entry["overlimit_count"] += 1
        entry["max_paragraph_count"] = max(entry["max_paragraph_count"], p_count)
        entry["max_char_count"] = max(entry["max_char_count"], c_count)
        entry["overlimit_ids"].append(n.id)

    novels_summary = sorted(
        summary_map.values(),
        key=lambda x: (-x["overlimit_count"], -x["max_paragraph_count"], x["novel_name"]),
    )

    return {
        "total_scanned": total_scanned,
        "total_matching": total_matching,
        "has_more": has_more,
        "last_id": last_id,
        "last_novel_name": last_novel_name,
        "last_chapter_names": last_chapter_names,
        "overlimit_total": len(items),
        "novel_count": len(novels_summary),
        "paragraph_limit": p_limit,
        "char_limit": c_limit,
        "novels_summary": novels_summary,
        "items": items,
    }


def to_chinese_numeral(num: int) -> str:
    """将正整数转换为常见中文序号（一、二、…、十、十一…），用于拆分章节标题递增。"""
    if num <= 0:
        return str(num)
    digits = ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九"]
    if num < 10:
        return digits[num]
    if num < 20:
        return "十" + (digits[num % 10] if num % 10 != 0 else "")
    if num < 100:
        tens, unit = divmod(num, 10)
        return digits[tens] + "十" + (digits[unit] if unit != 0 else "")
    if num < 1000:
        hundreds, rest = divmod(num, 100)
        if rest == 0:
            return digits[hundreds] + "百"
        if rest < 10:
            return digits[hundreds] + "百零" + digits[rest]
        if rest < 20:
            return digits[hundreds] + "百一" + to_chinese_numeral(rest)
        return digits[hundreds] + "百" + to_chinese_numeral(rest)
    return str(num)


def compute_auto_overlimit_chunk_sizes(total_lines: int) -> list:
    """按自定义一键分割规则计算每段语句条数列表：
    - 200 ~ 330 条：均分为 2 条（余数加在第 1 条）
    - > 330 条：按 165 条切分；若最后一条 < 80 条，则改为除以总分段数均分，余数加在第 1 条
    """
    n = int(total_lines)
    if n < 200:
        raise ValueError(f"当前章节共 {n} 条语句，不足 200 条，不适用一键分割规则（>= 200 条）")
    if n <= 330:
        base, rem = divmod(n, 2)
        return [base + rem, base]

    full_chunks, last_len = divmod(n, 165)
    if last_len == 0:
        return [165] * full_chunks
    if last_len >= 80:
        return [165] * full_chunks + [last_len]

    k = full_chunks + 1
    base, rem = divmod(n, k)
    return [base + rem] + [base] * (k - 1)


def _assign_split_chunk_names(orig_chapter_names: str, chunks: list, novel_id: int) -> list:
    """为拆分后的子片段生成清晰的 chapter_names 展示标签（重复片段按（一）、（二）…递增）。"""
    existing_titles = [
        t.strip() for t in re.findall(r'\[([^\]]+)\]', orig_chapter_names or '') if t.strip()
    ]
    base_fallback = (existing_titles[0] if existing_titles else (orig_chapter_names or f"章节{novel_id}").strip("[] "))
    current_heading = base_fallback
    raw_labels = []

    for chunk in chunks:
        matched = [t for t in existing_titles if any(line == t for line in chunk)]
        if matched:
            raw_labels.append(" ".join(f"[{h}]" for h in matched))
            current_heading = matched[-1]
        else:
            raw_labels.append(f"[{current_heading}]")

    counts = {}
    for lbl in raw_labels:
        counts[lbl] = counts.get(lbl, 0) + 1
    seen = {}
    final_labels = []
    for lbl in raw_labels:
        if counts[lbl] > 1:
            idx = seen.get(lbl, 0) + 1
            seen[lbl] = idx
            suffix = f"（{to_chinese_numeral(idx)}）"
            if lbl.count("[") == 1 and lbl.startswith("[") and lbl.endswith("]"):
                final_labels.append(f"[{lbl[1:-1]}{suffix}]")
            else:
                final_labels.append(f"{lbl}{suffix}")
        else:
            final_labels.append(lbl)
    return final_labels


def compute_novel_split_plan(
    novel,
    mode: str = "by_limit",
    max_paragraphs: int = 60,
    max_chars: Optional[int] = 2500,
    split_count: int = 2,
    include_shift_preview: bool = True,
) -> dict:
    """计算超限章节的拆分方案及后续 ID 顺延映射（不修改数据库）。"""
    from bean.beans import Novel

    lines, json_valid = parse_section_lines_from_json(novel.section_data_json)
    if not json_valid:
        raise ValueError("该记录的 JSON 数据已损坏，无法自动拆分，请先查看或删除")
    if len(lines) < 2:
        raise ValueError("该章节当前不足 2 条段落语句，无法拆分为多条；如需修改请点击编辑")

    chunks = []
    if mode == "auto_rule":
        sizes = compute_auto_overlimit_chunk_sizes(len(lines))
        cursor = 0
        for size in sizes:
            chunks.append(lines[cursor:cursor + size])
            cursor += size
    elif mode == "by_count":
        k = max(2, min(int(split_count or 2), len(lines)))
        base, rem = divmod(len(lines), k)
        cursor = 0
        for idx in range(k):
            size = base + (1 if idx < rem else 0)
            chunks.append(lines[cursor:cursor + size])
            cursor += size
    else:
        p_cap = max(1, int(max_paragraphs or 60))
        c_cap = max(0, int(max_chars or 0))
        buf = []
        buf_chars = 0
        for line in lines:
            line_len = len(line)
            if not buf:
                buf = [line]
                buf_chars = line_len
            elif len(buf) + 1 <= p_cap and (c_cap == 0 or buf_chars + line_len <= c_cap):
                buf.append(line)
                buf_chars += line_len
            else:
                chunks.append(buf)
                buf = [line]
                buf_chars = line_len
        if buf:
            chunks.append(buf)

        if len(chunks) < 2:
            raise ValueError("按当前设置的每条上限无需拆分（结果仍只有 1 条），请调小每条限制或改用“均分条数”")

    chunk_names = _assign_split_chunk_names(novel.chapter_names, chunks, novel.id)
    delta = len(chunks) - 1

    if include_shift_preview:
        after_rows = list(
            Novel.select(Novel.id, Novel.novel_name, Novel.chapter_names, Novel.current_state)
            .where(Novel.id > novel.id)
            .order_by(Novel.id.asc())
        )
        shifted_count = len(after_rows)
        state3_after_count = sum(1 for r in after_rows if r.current_state == 3)
        sample_shifts = [
            {
                "old_id": r.id,
                "new_id": r.id + delta,
                "novel_name": r.novel_name,
                "chapter_names": r.chapter_names,
                "current_state": r.current_state,
            }
            for r in after_rows[:5]
        ]
    else:
        shifted_count = 0
        state3_after_count = 0
        sample_shifts = []

    parts = []
    for idx, ch_lines in enumerate(chunks):
        parts.append({
            "target_id": novel.id + idx,
            "chapter_names": chunk_names[idx],
            "paragraph_count": len(ch_lines),
            "char_count": sum_text_len(ch_lines),
            "first_line": ch_lines[0][:80] if ch_lines else "",
            "last_line": ch_lines[-1][:80] if ch_lines else "",
            "lines": ch_lines,
        })

    return {
        "original_id": novel.id,
        "novel_name": novel.novel_name,
        "original_chapter_names": novel.chapter_names,
        "original_paragraph_count": len(lines),
        "original_char_count": sum_text_len(lines),
        "inserted_ids": [p["target_id"] for p in parts],
        "shift_delta": delta,
        "shifted_count": shifted_count,
        "state3_after_count": state3_after_count,
        "sample_shifts": sample_shifts,
        "parts": parts,
    }


def _apply_single_split_in_open_tx(
    database,
    novel_id: int,
    novel_name: str,
    orig_create_time,
    parts: list,
    running_max_id: int,
) -> int:
    """在已开启的事务中将单条记录替换为拆分子记录并顺延后续 ID，返回新的最大 ID。"""
    from bean.beans import Novel

    delta = len(parts) - 1
    has_later = Novel.select(Novel.id).where(Novel.id > novel_id).limit(1).exists()
    Novel.delete().where(Novel.id == novel_id).execute()

    if delta > 0 and has_later:
        temp_offset = running_max_id + delta + 100000
        database.execute_sql(
            "UPDATE novels SET id = id + ? WHERE id > ?",
            (temp_offset, novel_id),
        )
        database.execute_sql(
            "UPDATE novels SET id = id - ? WHERE id > ?",
            (temp_offset - delta, temp_offset),
        )

    for part in parts:
        obj_list = array_to_obj_list(0, part["lines"])
        Novel.insert(
            id=part["target_id"],
            chapter_names=part["chapter_names"],
            section_data_json=json.dumps(obj_list, ensure_ascii=False),
            after_analysis_data_json="",
            create_time=orig_create_time,
            novel_name=novel_name,
            current_state=1,
        ).execute()

    return max(running_max_id + delta, novel_id + delta)


def _sync_novels_sqlite_sequence(database) -> None:
    """同步 sqlite_sequence 表，防止 ID 顺延后自增主键复用旧值。"""
    seq_exists = database.execute_sql(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
    ).fetchone()
    if seq_exists:
        new_max_row = database.execute_sql("SELECT COALESCE(MAX(id), 0) FROM novels").fetchone()
        new_max = int(new_max_row[0] or 0)
        database.execute_sql(
            "UPDATE sqlite_sequence SET seq = ? WHERE name = 'novels' AND seq < ?",
            (new_max, new_max),
        )


def execute_novel_split_with_id_shift(
    novel_id: int,
    mode: str = "by_limit",
    max_paragraphs: int = 60,
    max_chars: Optional[int] = 2500,
    split_count: int = 2,
) -> dict:
    """将指定章节拆分为多条并插入到原 ID 位置，同时将原 ID 之后的全部章节 ID 顺延后移。"""
    from bean.beans import Novel

    database = get_db()
    novel = Novel.get_or_none(Novel.id == novel_id)
    if novel is None:
        raise LookupError(f"未找到 ID 为 {novel_id} 的章节")

    plan = compute_novel_split_plan(
        novel,
        mode=mode,
        max_paragraphs=max_paragraphs,
        max_chars=max_chars,
        split_count=split_count,
    )

    try:
        database.begin()
        max_id_row = database.execute_sql("SELECT COALESCE(MAX(id), 0) FROM novels").fetchone()
        running_max_id = int(max_id_row[0] or novel_id)
        _apply_single_split_in_open_tx(
            database=database,
            novel_id=novel_id,
            novel_name=novel.novel_name,
            orig_create_time=novel.create_time,
            parts=plan["parts"],
            running_max_id=running_max_id,
        )
        _sync_novels_sqlite_sequence(database)
        database.commit()
        return plan
    except Exception:
        traceback.print_exc()
        database.rollback()
        raise


def plan_batch_auto_split(
    novel_ids: Optional[list] = None,
    paragraph_limit: int = 100,
    char_limit: int = 5000,
    novel_name: Optional[str] = None,
    current_state: Optional[int] = 1,
    initial_cumulative_delta: int = 0,
    include_state3_count: bool = True,
) -> dict:
    """按一键规则（200-330拆2条，>330按165自动均衡）规划批量拆分及最终 ID 顺延预览。"""
    from bean.beans import Novel

    if novel_ids:
        target_ids = sorted({int(x) for x in novel_ids})
        candidates = list(Novel.select().where(Novel.id.in_(target_ids)).order_by(Novel.id.asc()))
    else:
        scan = scan_overlimit_novels(
            paragraph_limit=paragraph_limit,
            char_limit=char_limit,
            novel_name=novel_name,
            current_state=current_state,
        )
        scanned_ids = [item["id"] for item in scan["items"]]
        candidates = (
            list(Novel.select().where(Novel.id.in_(scanned_ids)).order_by(Novel.id.asc()))
            if scanned_ids
            else []
        )

    eligible_items = []
    skipped_items = []
    cumulative_delta = int(initial_cumulative_delta or 0)
    batch_shift_delta = 0
    total_new_parts = 0

    for n in candidates:
        lines, json_valid = parse_section_lines_from_json(n.section_data_json)
        p_count = len(lines)
        if not json_valid:
            skipped_items.append({
                "id": n.id,
                "novel_name": n.novel_name,
                "chapter_names": n.chapter_names,
                "paragraph_count": p_count,
                "reason": "分片 JSON 数据损坏，无法自动分割",
            })
            continue
        if p_count < 200:
            skipped_items.append({
                "id": n.id,
                "novel_name": n.novel_name,
                "chapter_names": n.chapter_names,
                "paragraph_count": p_count,
                "reason": f"共 {p_count} 条，不足 200 条（未达一键分割阈值）",
            })
            continue

        single_plan = compute_novel_split_plan(n, mode="auto_rule", include_shift_preview=False)
        final_start_id = n.id + cumulative_delta
        parts_preview = []
        for idx, p in enumerate(single_plan["parts"]):
            parts_preview.append({
                "target_id": final_start_id + idx,
                "chapter_names": p["chapter_names"],
                "paragraph_count": p["paragraph_count"],
                "char_count": p["char_count"],
            })

        eligible_items.append({
            "original_id": n.id,
            "novel_name": n.novel_name,
            "original_chapter_names": n.chapter_names,
            "original_paragraph_count": p_count,
            "original_char_count": sum_text_len(lines),
            "orig_create_time": n.create_time,
            "chunk_sizes": [p["paragraph_count"] for p in single_plan["parts"]],
            "final_target_ids": [p["target_id"] for p in parts_preview],
            "shift_delta": single_plan["shift_delta"],
            "parts_preview": parts_preview,
            "_raw_plan": single_plan,
        })
        cumulative_delta += single_plan["shift_delta"]
        batch_shift_delta += single_plan["shift_delta"]
        total_new_parts += len(parts_preview)

    state3_after_count = 0
    if include_state3_count and eligible_items:
        min_id = eligible_items[0]["original_id"]
        target_set = {it["original_id"] for it in eligible_items}
        state3_after_count = (
            Novel.select()
            .where((Novel.id > min_id) & (Novel.current_state == 3) & (~Novel.id.in_(target_set)))
            .count()
        )

    return {
        "scanned_count": len(candidates),
        "eligible_count": len(eligible_items),
        "skipped_count": len(skipped_items),
        "total_new_parts": total_new_parts,
        "batch_shift_delta": batch_shift_delta,
        "total_shift_delta": cumulative_delta,
        "state3_after_count": state3_after_count,
        "eligible_items": eligible_items,
        "skipped_items": skipped_items,
    }


def execute_batch_auto_split(
    novel_ids: Optional[list] = None,
    paragraph_limit: int = 100,
    char_limit: int = 5000,
    novel_name: Optional[str] = None,
    current_state: Optional[int] = 1,
) -> dict:
    """在单一事务内按原 ID 倒序执行批量一键分割，保证所有新 ID 与顺延 ID 完全精确。"""
    plan = plan_batch_auto_split(
        novel_ids=novel_ids,
        paragraph_limit=paragraph_limit,
        char_limit=char_limit,
        novel_name=novel_name,
        current_state=current_state,
    )
    if not plan["eligible_items"]:
        raise ValueError("当前范围内没有达到 200 条以上可一键分割的章节")

    database = get_db()
    try:
        database.begin()
        max_id_row = database.execute_sql("SELECT COALESCE(MAX(id), 0) FROM novels").fetchone()
        running_max_id = int(max_id_row[0] or 0)

        for item in reversed(plan["eligible_items"]):
            running_max_id = _apply_single_split_in_open_tx(
                database=database,
                novel_id=item["original_id"],
                novel_name=item["novel_name"],
                orig_create_time=item["orig_create_time"],
                parts=item["_raw_plan"]["parts"],
                running_max_id=running_max_id,
            )

        _sync_novels_sqlite_sequence(database)
        database.commit()
        return plan
    except Exception:
        traceback.print_exc()
        database.rollback()
        raise


def save_novel_sections_to_db(novel_name: str, sections: list, overwrite: bool = False) -> dict:
    """将分片后的章节写入数据库，支持在同一个事务内先清理旧数据后覆盖重导。"""
    from bean.beans import Novel, NovelName, Role

    database = get_db()
    deleted_data = None
    try:
        database.begin()
        if overwrite:
            deleted_data = purge_novel_records(novel_name)
        NovelName.create(novel_name=novel_name)
        Role.create(
            role_name="旁白",
            novel_name=novel_name,
            role_count=1,
            gender="无",
            is_bind=False,
            bind_audio_name="",
            chapter_count=0,
            presence_rate=0,
        )
        for sec in sections:
            max_section_text_obj_list = array_to_obj_list(0, sec["section_lines"])
            Novel.create(
                section_data_json=json.dumps(max_section_text_obj_list, ensure_ascii=False),
                after_analysis_data_json="",
                novel_name=novel_name,
                current_state=1,
                chapter_names=sec["chapter_names"],
            )
        database.commit()
        return {
            "novel_name": novel_name,
            "section_count": len(sections),
            "deleted_data": deleted_data,
        }
    except Exception:
        traceback.print_exc()
        database.rollback()
        raise


def split_novel_text_by_content_list(novel_content_list, novel_name):
    if len(novel_content_list) == 0:
        return False

    split_result = split_chapters_by_regex(novel_content_list, None)
    sections = build_novel_sections(split_result["chapters"], merge_short_chapters=True)
    if not sections:
        return False

    save_novel_sections_to_db(novel_name, sections, overwrite=False)
    return True
def split_novel_text_by_content_list_test(novel_content_list):
    if len(novel_content_list) == 0:
        return False

    section_re = re.compile("|".join(NOVEL_TITLE_PATTERNS), re.MULTILINE)
    input_novel_text_list = novel_content_list

    temp_max_section_text_list = []
    chapter_text_list = []
    chapter_names = ""
    chapter_text_array = []

    import utils.config as config
    from bean.beans import Novel, NovelName, Role
    from logger import log as logger_log
    save_the_chapter_name_list = []
    for (index, line) in enumerate(input_novel_text_list):
        if re.match(section_re, line):

            # line = re.sub(r'\s+', ' ', line)
            chapter_name = re.sub('(~+|\\*+|\\,+|\\?+|\\，+|\\?+)', '_', line.rstrip('\r\n'))
            print(f"匹配到章节名：{chapter_name}")
            if len(chapter_text_list) == 0:
                chapter_text_list.append(chapter_name)
            else:
                chapter_names += f"[{chapter_name}] "
                chapter_text_array.append(chapter_text_list)
                chapter_text_list = []
                chapter_text_list.append(chapter_name)
        else:
            line = line.replace(' ', '').replace('\n', '').replace('\r', '').replace('\t', '')

            if line != "" and len(chapter_text_list) > 0:
                chapter_text_list.append(line)
            if index == len(input_novel_text_list) - 1:
                chapter_text_array.append(chapter_text_list)
                chapter_names = ""
                chapter_text_list = []
        temp_max_section_text_list = []
        chapter_names = ""
    try:
        # db.begin()
        # NovelName.create(
        #     novel_name=novel_name
        # )
        # Role.create(
        #     role_name="旁白",
        #     novel_name=novel_name,
        #     role_count=1,
        #     gender="无",
        #     is_bind=False,
        #     bind_audio_name="",
        #     chapter_count=0,
        #     presence_rate=0,
        # )
        for (i, chapter_text) in enumerate(chapter_text_array):
            if len(temp_max_section_text_list) == 0:
                temp_max_section_text_list.extend(chapter_text)
                chapter_names += f"[{chapter_text[0]}]"
                continue
            top_chapter_text_len = sum_text_len(temp_max_section_text_list)
            current_chapter_text_len = sum_text_len(chapter_text)
            character_segmentation_size = config.load_config(config_path, "max_section_length")
            if top_chapter_text_len + current_chapter_text_len > character_segmentation_size:
                max_section_text_obj_list = array_to_obj_list(0, temp_max_section_text_list)
                save_the_chapter_name_list.append(chapter_names)
                # Novel.create(
                #     section_data_json=json.dumps(max_section_text_obj_list, ensure_ascii=False),
                #     after_analysis_data_json="",
                #     novel_name=novel_name,
                #     current_state=1,
                #     chapter_names=chapter_names
                # )
                temp_max_section_text_list = []
                chapter_names = f"[{chapter_text[0]}]"
                temp_max_section_text_list.extend(chapter_text)
                if i == len(chapter_text_array) - 1:
                    print("到达最后一章节")
                    logger_log("到达最后一章节")
                    max_section_text_obj_list = array_to_obj_list(0, temp_max_section_text_list)
                    save_the_chapter_name_list.append(chapter_names)
                    # Novel.create(
                    #     section_data_json=json.dumps(max_section_text_obj_list, ensure_ascii=False),
                    #     after_analysis_data_json="",
                    #     novel_name=novel_name,
                    #     current_state=1,
                    #     chapter_names=chapter_names
                    # )
                continue

            temp_max_section_text_list.extend(chapter_text)
            chapter_names += f" [{chapter_text[0]}]"
            if i == len(chapter_text_array) - 1:
                max_section_text_obj_list = array_to_obj_list(0, temp_max_section_text_list)
                save_the_chapter_name_list.append(chapter_names)
                # Novel.create(
                #     section_data_json=json.dumps(max_section_text_obj_list, ensure_ascii=False),
                #     after_analysis_data_json="",
                #     novel_name=novel_name,
                #     current_state=1,
                #     chapter_names=chapter_names
                # )
        # db.commit()
        return save_the_chapter_name_list
    except Exception as e:
        traceback.print_exc()
        # get_db().rollback()

if __name__ == '__main__':
    # TODO 添加数据时，得判断小说名是否存在
    # novel_path = "望长天2.txt"
    # novel_name = novel_path.replace(".txt", "")
    # # novel_path = "D:\\Projects\\Python\\lively\\utils\\test.txt"
    # with open(novel_path, "r", encoding="utf-8") as f:
    #     novel_text_list = f.readlines()
    # split_novel_text_by_content_list(novel_text_list, novel_name)
    with open("赤心巡天(情何以甚).txt","r", encoding="utf-8") as f:
        file_lines = f.readlines()
        chapter_name_list = []
    #     split_novel_text_by_content_list
    chapter_name_list = split_novel_text_by_content_list_test(file_lines)
    for chapter_name in chapter_name_list:
        print(chapter_name)
    TITLE_PATTERNS = [
        r'^[　]{0,20}[\s]*[第][0-9零一二两三四五六七八九十百千万]+[卷章集回]\s*.{0,20}$',
        r'^[　]{0,20}[\s]*[0-9零一二两三四五六七八九十百千万]+[卷章集回]\s*.{0,20}$',
        r'^[　]{0,20}[\s]*[0-9]+[、]\s*.{0,20}$',
        r'^[　]{0,20}[\s]*[0-9]+\s+.{0,20}$',
    ]
    section_re = re.compile("|".join(TITLE_PATTERNS), re.MULTILINE)
    print(re.match(section_re, "第一章 他惊人的毅力并无观众"))

    print(re.match(section_re, "第三章 此恨难偿！"))
