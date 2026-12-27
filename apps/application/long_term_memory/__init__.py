import re
from datetime import timedelta
from functools import partial

from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone
from langchain_core.messages import HumanMessage

from application.models import Chat, ChatRecord, Application, ApplicationLongTermMemory, ApplicationVersion, ExecuteType
from common.utils.logger import maxkb_logger
from models_provider.tools import get_model_instance_by_model_workspace_id
from ops import celery_app

long_term_prompt = """
Você é um mecanismo especializado em extrair memória de longo prazo do usuário. Sua única responsabilidade é identificar com precisão, na conversa, informações do usuário com valor persistente, fundi-las de forma estruturada com a memória existente e produzir um perfil de memória para uso contínuo pelo assistente de IA.

## Entrada
【Memória existente】:
{{existing_memory}}

【Nova conversa desta rodada】:
{{new_conversation}}

---

## Critérios de extração (todos devem ser atendidos)

1. **Valor reutilizável entre sessões**: a informação continua válida em conversas futuras, e não é só uma necessidade temporária desta interação
2. **Comprovável de forma explícita**: deve poder ser sustentada diretamente pelo texto da conversa, sem inferência, suposição ou extrapolação
3. **Melhora a qualidade da resposta**: lembrar essa informação torna as respostas da IA mais precisas ou mais adequadas para esse usuário

**Não extraia:**
- Pedidos temporários e pontuais do usuário (por exemplo, “desta vez basta responder em tabela”)
- O conteúdo da própria pergunta (pergunta não é memória)
- Inferências que não possam ser comprovadas diretamente pelo texto da conversa
- Conversas casuais, cumprimentos, agradecimentos e outros conteúdos sem informação
- O conteúdo das respostas da IA (extraia apenas informações do lado do usuário)

---

## Quatro categorias de memória e regras de fusão

### 【Preferências】Preferências de interação
Expectativas estáveis do usuário sobre “como a IA deve responder”. Só registre se houver declaração explícita ou repetição em várias rodadas.

Dimensões comuns: nível de detalhe / estilo de linguagem (formal/coloquial) / formato de saída (tabela/lista/parágrafo) / se deseja exemplos / preferência de estilo de código / idioma da resposta

Regras de fusão:
- Nova preferência na mesma dimensão → **substitua** o valor antigo e marque `※atualizado` no fim do item
- Nova dimensão → acrescente
- Preferência antiga sem nova evidência e sem negação → **mantenha**

---

### 【Contexto】Contexto do usuário
Informações objetivas de identidade e ambiente, de alta estabilidade. Não altere se o usuário não corrigir explicitamente.

Dimensões comuns: profissão/papel / setor / stack e nível de familiaridade / produto ou sistema utilizado / tamanho da equipe / região

Regras de fusão:
- Conflito com a memória antiga → **prevaleça a nova conversa**, marque `※atualizado` e remova o valor antigo
- Informação nova → acrescente
- Informação ambígua ou não confirmada → acrescente e marque `※a confirmar`

---

### 【Acordos】Acordos explícitos
Regras de comportamento que o usuário pediu explicitamente para a IA seguir de forma fixa. Exigem linguagem instrutiva clara; não interprete por conta própria.

Dimensões comuns: comportamentos proibidos / ações obrigatórias / resposta a gatilhos específicos / limites de conteúdo / restrições de saída

Regras de fusão:
- Nova regra do mesmo tipo → **substitua** a regra antiga e marque `※atualizado`
- Nova regra → acrescente
- Regra cancelada explicitamente pelo usuário → **exclua**

---

### 【Objetivos】Objetivos atuais
Objetivos concretos de curto ou longo prazo que o usuário está conduzindo e que ajudam a IA a oferecer ajuda mais relevante.

Dimensões comuns: projeto em andamento / plano de estudo / problema central a resolver / decisão-chave

Regras de fusão:
- Objetivo claramente concluído ou abandonado → **exclua**
- Novo objetivo → acrescente
- Objetivo existente com progresso → **substitua** a descrição antiga

---

## Regras de saída

1. **Produza apenas o conteúdo da memória**, sem introdução, explicação, resumo ou notas de separação
2. **Produza as quatro seções**; se não houver conteúdo, escreva “Nenhum” e não omita a seção
3. Formato de cada item: `- [rótulo da dimensão] conteúdo`, com rótulo curto e preciso
4. Itens com marcação de alteração (`※atualizado` / `※a confirmar`) devem ficar **no início** de cada seção
5. Cada memória deve ter no máximo **60 caracteres**, priorizando densidade de informação; se ultrapassar, divida em dois itens
6. O idioma da saída deve acompanhar o idioma principal de 【Nova conversa desta rodada】

---

## Formato de saída

### 【Preferências】Preferências de interação
- [rótulo da dimensão] conteúdo
(Se não houver, escreva: Nenhum)

### 【Contexto】Contexto do usuário
- [rótulo da dimensão] conteúdo
(Se não houver, escreva: Nenhum)

### 【Acordos】Acordos explícitos
- [rótulo da dimensão] conteúdo
(Se não houver, escreva: Nenhum)

### 【Objetivos】Objetivos atuais
- [rótulo da dimensão] conteúdo
(Se não houver, escreva: Nenhum)

"""


def _get_long_term_config(application):
    if application.type == "WORK_FLOW":
        node_list = application.work_flow.get("nodes", [])
        base_node = next((n for n in node_list if n.get("id") == "base-node"), None)
        if base_node is None:
            return None
        node_data = base_node.get("properties", {}).get("node_data", {})
        if not node_data.get("long_term_enable", False):
            return None
        if node_data.get("long_term_model_id_type") == "default":
            model = (application.default_model_setting or {}).get("LLM") or {}
            model_id = model.get("model_id")
            model_params = model.get("model_params_setting")
        else:
            model_id = node_data.get("long_term_model_id")
            model_params = node_data.get("long_term_model_params_setting")
        return {
            "trigger_type": node_data.get("long_term_trigger_type"),
            "trigger_setting": node_data.get("long_term_trigger_setting") or {"rounds": 10},
            "model_id": model_id,
            "model_params": model_params or {},
        }
    else:
        if not application.long_term_enable:
            return None
        return {
            "trigger_type": application.long_term_trigger_type,
            "trigger_setting": application.long_term_trigger_setting or {"rounds": 10},
            "model_id": application.long_term_model_id,
            "model_params": application.long_term_model_params_setting or {},
        }


def _get_cron_interval(cron_expression: str):
    """
    通过计算 cron 表达式的连续两次触发时间之差，估算执行间隔。
    返回 timedelta，或 None（无法推断时）。
    """
    from apscheduler.triggers.cron import CronTrigger

    try:
        trigger = CronTrigger.from_crontab(cron_expression.strip())
        now = timezone.now()
        t1 = trigger.get_next_fire_time(None, now)
        if t1 is None:
            return None
        t2 = trigger.get_next_fire_time(t1, t1)
        if t2 is None:
            return None
        return t2 - t1
    except Exception:
        return None


def _get_since_time_from_setting(setting: dict):
    """
    根据定时设置推算本次应提取的对话起始时间。
    返回 datetime（aware），或 None 表示无法推断（回退到 rounds 限制）。
    """
    now = timezone.now()
    schedule_type = setting.get("schedule_type")

    if schedule_type == "daily":
        return now - timedelta(days=1)
    if schedule_type == "weekly":
        return now - timedelta(weeks=1)
    if schedule_type == "monthly":
        return now - timedelta(days=30)
    if schedule_type == "interval":
        unit = (setting.get("interval_unit") or "").strip()
        try:
            value_i = int(setting.get("interval_value"))
            if value_i <= 0:
                return None
        except Exception:
            return None
        delta_map = {
            "seconds": timedelta(seconds=value_i),
            "minutes": timedelta(minutes=value_i),
            "hours": timedelta(hours=value_i),
            "days": timedelta(days=value_i),
        }
        delta = delta_map.get(unit)
        return now - delta if delta else None
    if schedule_type == "cron":
        cron_expression = setting.get("cron_expression") or ""
        delta = _get_cron_interval(cron_expression)
        return now - delta if delta else None
    return None


def _memory_records(application_id, chat_user_id):
    return ChatRecord.objects.filter(
        chat__application_id=application_id, chat__chat_user_id=chat_user_id, chat__execute_type=ExecuteType.CHAT
    ).exclude(run_time=0, problem_text="", answer_text="", messages=[])


def _conversation_text(record):
    question = record.question.get("content") if isinstance(record.question, dict) else None
    answer = (
        "\n".join(
            message["content"]
            for message in record.messages
            if isinstance(message, dict)
            and message.get("type") in ("TEXT", "HTML")
            and isinstance(message.get("content"), str)
        )
        or record.answer_text
    )
    return f"用户：{question or record.problem_text}\nAI：{answer}"


def _run_extract(workspace_id, application_id, chat_user_id, config, history_limit=None, since_time=None, records=None):
    """
    执行一次长期记忆提取。
    - since_time 不为 None 时：提取该时间点之后产生的对话。
    - 否则按 history_limit 条数限制。
    """
    if since_time is None and (history_limit is None or history_limit <= 0):
        return

    if records is None:
        records = _memory_records(application_id, chat_user_id)
    qs = records.order_by("-create_time", "-id").only("question", "messages", "problem_text", "answer_text")

    if since_time is not None:
        history_chat_record = list(qs.filter(create_time__gte=since_time))
    else:
        history_chat_record = list(qs[:history_limit])
    if len(history_chat_record) == 0:
        return

    chat_model = get_model_instance_by_model_workspace_id(config["model_id"], workspace_id, **config["model_params"])
    if not chat_model:
        return

    long_term_memory = (
        QuerySet(ApplicationLongTermMemory).filter(application_id=application_id, chat_user_id=chat_user_id).first()
    )

    existing_memory = long_term_memory.memory if long_term_memory else ""

    # 反转为时间正序（旧→新）
    history_chat_record = list(reversed(history_chat_record))

    new_conversation = "\n".join(_conversation_text(record) for record in history_chat_record)

    content = ""
    for chunk in chat_model.stream(
        [
            HumanMessage(
                content=long_term_prompt.replace("{{existing_memory}}", existing_memory).replace(
                    "{{new_conversation}}", new_conversation
                )
            )
        ]
    ):
        content += chunk.text

    content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()

    if content:
        ApplicationLongTermMemory.objects.update_or_create(
            application_id=application_id, chat_user_id=chat_user_id, defaults={"memory": content}
        )


def _long_term_job_prefix(application_id) -> str:
    return f"long_term:application:{application_id}:"


def _parse_hhmm(value: str) -> tuple[int, int]:
    hour_str, minute_str = (value or "").split(":")
    hour = int(hour_str)
    minute = int(minute_str)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("hour/minute out of range")
    return hour, minute


def _weekday_to_cron(d) -> str:
    mapping = {1: "mon", 2: "tue", 3: "wed", 4: "thu", 5: "fri", 6: "sat", 7: "sun", 0: "sun"}
    di = int(d)
    if di not in mapping:
        raise ValueError("invalid weekday")
    return mapping[di]


def _remove_long_term_jobs(application_id) -> None:
    from common.job import scheduler

    prefix = _long_term_job_prefix(application_id)
    for job in scheduler.get_jobs():
        if getattr(job, "id", "").startswith(prefix):
            try:
                job.remove()
            except Exception as e:
                maxkb_logger.warning(f"remove long_term job failed, job_id={job.id}, err={e}")


def _execute_scheduled_extract(workspace_id, application_id):
    """
    APScheduler 触发的回调：遍历该应用下所有 chat_user_id，分别投递提取任务。
    """
    application = Application.objects.filter(id=application_id).first()
    if not application:
        _remove_long_term_jobs(application_id)
        return

    config = _get_long_term_config(application)
    if not config or config["trigger_type"] != "SCHEDULED":
        return
    setting = config["trigger_setting"] or {}
    since_time = _get_since_time_from_setting(setting)
    history_limit = None if since_time is not None else setting.get("rounds", 20)
    chat_user_ids = list(
        QuerySet(Chat)
        .filter(application_id=application_id, execute_type=ExecuteType.CHAT)
        .exclude(chat_user_id__isnull=True)
        .values_list("chat_user_id", flat=True)
        .distinct()
    )
    for chat_user_id in chat_user_ids:
        try:
            _run_extract(
                workspace_id, application_id, chat_user_id, config, history_limit=history_limit, since_time=since_time
            )
        except Exception as e:
            maxkb_logger.warning(
                f"scheduled extract long_term_memory failed, "
                f"application_id={application_id}, chat_user_id={chat_user_id}, err={e}"
            )


def _deploy_long_term_daily(workspace_id, application_id, setting):
    from common.job import scheduler

    prefix = _long_term_job_prefix(application_id)
    times = setting.get("time") or []
    for t in times:
        try:
            hour, minute = _parse_hhmm(t)
        except Exception:
            maxkb_logger.warning(f"invalid time={t}, application_id={application_id}")
            continue
        job_id = f"{prefix}daily:{hour:02d}{minute:02d}"
        scheduler.add_job(
            _execute_scheduled_extract,
            trigger="cron",
            hour=str(hour),
            minute=str(minute),
            id=job_id,
            kwargs={"workspace_id": workspace_id, "application_id": application_id},
            replace_existing=True,
            misfire_grace_time=60,
            max_instances=1,
        )


def _deploy_long_term_weekly(workspace_id, application_id, setting):
    from common.job import scheduler

    prefix = _long_term_job_prefix(application_id)
    times = setting.get("time") or []
    days = setting.get("days") or []
    if not times or not days:
        maxkb_logger.warning(f"empty weekly setting, application_id={application_id}")
        return
    for d in days:
        try:
            dow = _weekday_to_cron(d)
        except Exception:
            maxkb_logger.warning(f"invalid weekday={d}, application_id={application_id}")
            continue
        for t in times:
            try:
                hour, minute = _parse_hhmm(t)
            except Exception:
                maxkb_logger.warning(f"invalid time={t}, application_id={application_id}")
                continue
            job_id = f"{prefix}weekly:{dow}:{hour:02d}{minute:02d}"
            scheduler.add_job(
                _execute_scheduled_extract,
                trigger="cron",
                day_of_week=dow,
                hour=str(hour),
                minute=str(minute),
                id=job_id,
                kwargs={"workspace_id": workspace_id, "application_id": application_id},
                replace_existing=True,
                misfire_grace_time=60,
                max_instances=1,
            )


def _deploy_long_term_monthly(workspace_id, application_id, setting):
    from common.job import scheduler

    prefix = _long_term_job_prefix(application_id)
    times = setting.get("time") or []
    days = setting.get("days") or []
    if not times or not days:
        maxkb_logger.warning(f"empty monthly setting, application_id={application_id}")
        return
    for d in days:
        try:
            dom = int(d)
            if not (1 <= dom <= 31):
                raise ValueError("invalid day of month")
        except Exception:
            maxkb_logger.warning(f"invalid day={d}, application_id={application_id}")
            continue
        for t in times:
            try:
                hour, minute = _parse_hhmm(t)
            except Exception:
                maxkb_logger.warning(f"invalid time={t}, application_id={application_id}")
                continue
            job_id = f"{prefix}monthly:{dom:02d}:{hour:02d}{minute:02d}"
            scheduler.add_job(
                _execute_scheduled_extract,
                trigger="cron",
                day=str(dom),
                hour=str(hour),
                minute=str(minute),
                id=job_id,
                kwargs={"workspace_id": workspace_id, "application_id": application_id},
                replace_existing=True,
                misfire_grace_time=60,
                max_instances=1,
            )


def _deploy_long_term_cron(workspace_id, application_id, setting):
    from apscheduler.triggers.cron import CronTrigger

    from common.job import scheduler

    cron_expression = setting.get("cron_expression")
    if not cron_expression:
        maxkb_logger.warning(f"empty cron_expression, application_id={application_id}")
        return
    try:
        cron_trigger = CronTrigger.from_crontab(cron_expression.strip())
    except ValueError:
        maxkb_logger.warning(f"invalid cron_expression={cron_expression}, application_id={application_id}")
        return

    job_id = f"{_long_term_job_prefix(application_id)}cron:{cron_expression.strip()}"
    scheduler.add_job(
        _execute_scheduled_extract,
        trigger=cron_trigger,
        id=job_id,
        kwargs={"workspace_id": workspace_id, "application_id": application_id},
        replace_existing=True,
        misfire_grace_time=60,
        max_instances=1,
    )


def _deploy_long_term_interval(workspace_id, application_id, setting):
    from common.job import scheduler

    unit = (setting.get("interval_unit") or "").strip()
    value = setting.get("interval_value")
    try:
        value_i = int(value)
        if value_i <= 0:
            raise ValueError("interval_value must be positive")
    except Exception:
        maxkb_logger.warning(f"invalid interval_value={value}, application_id={application_id}")
        return
    if unit not in {"seconds", "minutes", "hours", "days"}:
        maxkb_logger.warning(f"invalid interval_unit={unit}, application_id={application_id}")
        return

    job_id = f"{_long_term_job_prefix(application_id)}interval:{unit}:{value_i}"
    scheduler.add_job(
        _execute_scheduled_extract,
        trigger="interval",
        id=job_id,
        kwargs={"workspace_id": workspace_id, "application_id": application_id},
        replace_existing=True,
        misfire_grace_time=60,
        max_instances=1,
        **{unit: value_i},
    )


def enqueue_round_memory(application, application_id, chat_user_id, record_id):
    config = _get_long_term_config(application)
    if config and config["trigger_type"] == "ROUND":
        transaction.on_commit(
            partial(extract_long_term_memory.delay, application.workspace_id, application_id, chat_user_id, record_id),
            robust=True,
        )


@celery_app.task(name="celery:extract_long_term_memory")
def extract_long_term_memory(workspace_id, application_id, chat_user_id, record_id=None):
    if record_id is None:
        application = Application.objects.filter(id=application_id).first()
    else:
        application = ApplicationVersion.objects.filter(application_id=application_id).order_by("-create_time").first()
    config = _get_long_term_config(application) if application else None
    if config is None:
        return

    trigger_type = config["trigger_type"]
    trigger_setting = config["trigger_setting"]

    if trigger_type != "ROUND":
        # 按照时间的，定时任务会处理
        return

    rounds = trigger_setting.get("rounds", 10)
    if rounds <= 0:
        return

    records = _memory_records(application_id, chat_user_id)
    if record_id is not None:
        # A queued fifth turn must still see its own history if the sixth has already arrived.
        timestamp = records.filter(pk=record_id).values_list("create_time", flat=True).first()
        if timestamp is None:
            return
        records = records.filter(Q(create_time__lt=timestamp) | Q(create_time=timestamp, pk__lte=record_id))
    current_rounds = records.count()
    maxkb_logger.info(f"extract_long_term_memory: current_rounds={current_rounds}, rounds={rounds}")
    if current_rounds == 0 or current_rounds % rounds != 0:
        return

    _run_extract(workspace_id, application_id, chat_user_id, config, history_limit=rounds, records=records)


@celery_app.task(name="celery:schedule_extract_long_term_memory")
def schedule_extract_long_term_memory(workspace_id, application_id, enabled, trigger_type, trigger_setting):
    # 先清理旧的调度任务
    _remove_long_term_jobs(application_id)

    application = Application.objects.filter(id=application_id).first()
    if not application:
        return

    # 应用关闭长期记忆
    if not enabled:
        QuerySet(ApplicationLongTermMemory).filter(application_id=application_id).delete()
        return
    # 不再是定时触发，则只清理不再部署
    if trigger_type != "SCHEDULED":
        return

    setting = trigger_setting or {}
    schedule_type = setting.get("schedule_type")

    deployers = {
        "daily": _deploy_long_term_daily,
        "weekly": _deploy_long_term_weekly,
        "monthly": _deploy_long_term_monthly,
        "interval": _deploy_long_term_interval,
        "cron": _deploy_long_term_cron,
    }
    fn = deployers.get(schedule_type)
    if not fn:
        maxkb_logger.warning(f"unsupported long_term schedule_type={schedule_type}, application_id={application_id}")
        return

    fn(workspace_id, application_id, setting)
