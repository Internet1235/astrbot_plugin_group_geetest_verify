import asyncio
import logging
from collections import deque
from types import SimpleNamespace
from urllib.parse import quote


logger = logging.getLogger(__name__)
VERIFY_INTENTS = (1 << 24) | (1 << 26)
MEMBER_EVENTS = ("group_member_add", "group_member_remove", "interaction_create")
_CLASS_PARSERS = {}


class QQMemberEvents:
    def __init__(self, plugin):
        self.plugin = plugin
        self._patched = {}
        self._class_keys = set()
        self._joining = set()
        self._seen_event_ids = set()
        self._seen_event_order = deque()
        self._tasks = set()
        self._patch_task = None
        self._closed = False
        self._install_class_parsers()

    async def patch_platforms_once(self):
        manager = getattr(self.plugin.context, "platform_manager", None)
        platforms = getattr(manager, "platform_insts", ()) or ()
        for platform in platforms:
            try:
                meta = platform.meta()
                if meta.name not in {"qq_official", "qq_official_webhook"}:
                    continue
                client = getattr(platform, "client", None)
                if client is None:
                    continue
                self._patch_client(str(meta.id), meta.name, platform, client)
                if meta.name == "qq_official":
                    await self._ensure_member_intent(platform, client)
                for connection in self._connections(platform, client):
                    if connection is not None:
                        self._patch_connection(connection, client)
            except Exception:
                logger.exception("[Geetest Verify] 接入 QQ 官方群成员事件失败")

    def _patch_client(self, platform_id, platform_name, platform, client):
        state = self._patched.get(platform_id)
        if state and state["client"] is not client:
            self._restore_client(platform_id)
            state = None
        if state:
            return

        old_handlers = {}
        owned_handlers = {}
        for event_name in MEMBER_EVENTS:
            callback_name = "on_" + event_name
            original = getattr(client, callback_name, None)
            if getattr(original, "__qq_geetest_member_handler__", False):
                original = getattr(original, "__qq_geetest_original__", None)
            old_handlers[callback_name] = original

            def make_handler(name, previous):
                async def handler(data):
                    task = asyncio.current_task()
                    if task is not None:
                        self._tasks.add(task)
                    try:
                        if not self._closed:
                            if name == "interaction_create":
                                if await self._handle_click(platform_id, client, platform_name, data):
                                    return
                            elif name == "group_member_add":
                                await self._handle_member_add(platform_id, client, platform_name, data)
                            else:
                                await self._handle_member_remove(platform_id, client, platform_name, data)
                        if previous is not None:
                            result = previous(data)
                            if hasattr(result, "__await__"):
                                await result
                    finally:
                        if task is not None:
                            self._tasks.discard(task)

                handler.__qq_geetest_member_handler__ = True
                handler.__qq_geetest_original__ = previous
                return handler

            handler = make_handler(event_name, original)
            setattr(client, callback_name, handler)
            owned_handlers[callback_name] = handler

        self._patched[platform_id] = {
            "client": client,
            "platform": platform,
            "old_handlers": old_handlers,
            "owned_handlers": owned_handlers,
            "connections": {},
        }

    @staticmethod
    def _connections(platform, client):
        helper = getattr(platform, "webhook_helper", None)
        return (getattr(client, "_connection", None), getattr(helper, "_connection", None))

    def _patch_connection(self, connection, client):
        parser_map = getattr(connection, "parser", None)
        if not isinstance(parser_map, dict):
            return
        state = next(
            (item for item in self._patched.values() if item["client"] is client),
            None,
        )
        if state is None or id(connection) in state["connections"]:
            return
        old_parsers = {}
        owned_parsers = {}
        for event_name in MEMBER_EVENTS:
            if event_name in parser_map:
                continue
            parser_name = "parse_" + event_name
            parser = getattr(connection, parser_name, None)
            if parser is None:
                parser = self._make_parser(client, event_name, connection)
            old_parsers[event_name] = None
            parser_map[event_name] = parser
            owned_parsers[event_name] = parser
        state["connections"][id(connection)] = (connection, old_parsers, owned_parsers)

    def _install_class_parsers(self):
        try:
            from botpy.connection import ConnectionState
        except ImportError:
            return
        for event_name in MEMBER_EVENTS:
            parser_name = "parse_" + event_name
            key = (ConnectionState, parser_name)
            record = _CLASS_PARSERS.get(key)
            if record is not None:
                if key not in self._class_keys:
                    record["users"] += 1
                    self._class_keys.add(key)
                continue
            if getattr(ConnectionState, parser_name, None) is not None:
                continue
            parser = self._make_parser(None, event_name)
            parser.__name__ = parser_name
            parser.__qualname__ = f"ConnectionState.{parser_name}"
            setattr(ConnectionState, parser_name, parser)
            _CLASS_PARSERS[key] = {"parser": parser, "users": 1}
            self._class_keys.add(key)

    @staticmethod
    def _make_parser(client, event_name, bound_connection=None):
        def dispatch(connection, payload):
            data = dict(payload.get("d", {}) or {}) if isinstance(payload, dict) else {}
            if isinstance(payload, dict):
                data["_event_id"] = str(payload.get("id") or "")
            dispatch = getattr(connection, "_dispatch", None)
            if callable(dispatch):
                dispatch(event_name, data)
                return
            target = client or getattr(connection, "client", None) or getattr(connection, "_client", None)
            if target is not None:
                target.ws_dispatch(event_name, data)

        if bound_connection is not None:
            return lambda payload: dispatch(bound_connection, payload)
        return dispatch

    async def _ensure_member_intent(self, platform, client):
        intent_object = getattr(client, "intents", 0)
        current = getattr(intent_object, "value", intent_object)
        if not isinstance(current, int):
            current = 0
        required = current | VERIFY_INTENTS
        if hasattr(intent_object, "value"):
            intent_object.value = required
        else:
            client.intents = required
        intents = getattr(platform, "intents", None)
        if hasattr(intents, "value"):
            try:
                intents.value = getattr(intents, "value", 0) | VERIFY_INTENTS
            except (AttributeError, TypeError):
                logger.debug("[Geetest Verify] QQ 平台 Intents 对象不可写，已更新客户端订阅值")

        connection = getattr(client, "_connection", None)
        for session in getattr(connection, "_session_list", ()) or ():
            if isinstance(session, dict):
                session["intent"] = required

        for websocket in list(getattr(client, "_active_websockets", ()) or ()):
            session = getattr(websocket, "_session", None)
            if not isinstance(session, dict) or session.get("intent", 0) & VERIFY_INTENTS == VERIFY_INTENTS:
                continue
            session["intent"] = required
            session["session_id"] = ""
            session["last_seq"] = 0
            try:
                close = getattr(websocket, "close", None)
                if callable(close):
                    await close()
                else:
                    socket = getattr(websocket, "_conn", None)
                    if socket is not None and not getattr(socket, "closed", True):
                        await socket.close()
                logger.info("[Geetest Verify] 已重连 QQ WebSocket 以应用群成员事件订阅")
            except Exception:
                logger.exception("[Geetest Verify] 应用 QQ 群成员事件订阅时重连失败")
        if required != current:
            logger.info("[Geetest Verify] 已启用 QQ 群成员事件订阅，Intents=%s", required)

    @staticmethod
    async def _deny_click(api, interaction_id):
        http = getattr(api, '_http', None)
        if not hasattr(http, 'check_session') or not hasattr(http, 'is_sandbox'):
            await api.on_interaction_result(interaction_id, 4)
            logger.info('[Geetest Verify] 数学按钮拒绝回执走 SDK，HTTP 状态未知')
            return
        await http.check_session()
        host = 'sandbox.api.bot.qq.com' if http.is_sandbox else 'api.bot.qq.com'
        url = f'https://{host}/interactions/{quote(str(interaction_id), safe="")}'
        async with http._session.request(
            method='PUT', url=url, headers=http._headers, json={'code': 4}, allow_redirects=False
        ) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(f'QQ ACK HTTP {response.status}')
            return response.status

    async def _handle_click(self, platform_id, client, platform_name, item):
        value = self.plugin._get_raw_value
        resolved = value(value(item, 'data') or {}, 'resolved') or {}
        token = value(resolved, 'button_data')
        if not isinstance(token, str) or not token.startswith('gv:'):
            return False
        logger.info('[Geetest Verify] 收到数学按钮点击')
        gid = value(item, 'group_openid')
        uid = value(item, 'group_member_openid')
        interaction_id = value(item, 'id') or value(item, 'event_id') or value(item, '_event_id')
        if not interaction_id:
            logger.warning('[Geetest Verify] 数学按钮缺少交互 ID，无法回执')
            return True
        key = f'{gid}:{uid}'
        state = self.plugin.db.get_cached(key) if gid and uid else None
        valid = (
            bool(gid and uid)
            and state
            and state.get('status') == 'pending'
            and state.get('verify_method') == 'math'
            and token in state.get('qq_choices', {})
        )
        if valid:
            answer = state.pop('qq_choices')[token]
        try:
            if valid:
                await client.api.on_interaction_result(interaction_id, 0)
            else:
                loop = asyncio.get_running_loop()
                start = loop.time()
                status = await asyncio.wait_for(self._deny_click(client.api, interaction_id), 3)
                if status:
                    logger.info('[Geetest Verify] 数学按钮拒绝 code=4 HTTP %d，耗时 %.0f ms',
                                status, (loop.time() - start) * 1000)
        except asyncio.TimeoutError:
            logger.warning('[Geetest Verify] QQ 数学按钮回执超时')
        except Exception:
            logger.warning('[Geetest Verify] QQ 按钮回执失败', exc_info=True)
        if valid and self.plugin.db.get_cached(key) is state:
            event = self._event(platform_id, platform_name, client, {
                'group_openid': gid, 'author': {'member_openid': uid},
                '_event_id': value(item, 'event_id') or value(item, '_event_id'),
            })
            event.message_str = str(answer)
            event.stop_event = lambda: None
            await self.plugin._process_verification_message(event)
        return True

    async def _handle_member_add(self, platform_id, client, platform_name, item):
        data = dict(item) if isinstance(item, dict) else vars(item)
        if self._was_event_seen(platform_id, data):
            return
        group = str(data.get("group_openid") or "")
        member = str(data.get("member_openid") or "")
        if not group or not member:
            missing = [name for name, value in (("group_openid", group), ("member_openid", member)) if not value]
            logger.warning("[Geetest Verify] QQ 入群事件缺少必要字段: %s", ", ".join(missing))
            return
        key = (platform_id, group, member)
        if key in self._joining:
            return
        state_key = f"{group}:{member}"
        cached = self.plugin.db.get_cached(state_key)
        if cached and (not isinstance(cached, dict) or cached.get("status") in {"pending", "verified", "bypassed"}):
            return
        self._joining.add(key)
        try:
            event = self._event(platform_id, platform_name, client, data)
            await self.plugin._process_new_member(event)
        finally:
            self._joining.discard(key)

    async def _handle_member_remove(self, platform_id, client, platform_name, item):
        data = dict(item) if isinstance(item, dict) else vars(item)
        if self._was_event_seen(platform_id, data):
            return
        event = self._event(platform_id, platform_name, client, data)
        await self.plugin._process_member_decrease(event)

    def _was_event_seen(self, platform_id, data):
        event_id = str(data.get("_event_id") or "")
        if not event_id:
            return False
        key = (platform_id, event_id)
        if key in self._seen_event_ids:
            return True
        if len(self._seen_event_order) >= 4096:
            self._seen_event_ids.discard(self._seen_event_order.popleft())
        self._seen_event_ids.add(key)
        self._seen_event_order.append(key)
        return False

    @staticmethod
    def _event(platform_id, platform_name, client, data):
        return SimpleNamespace(
            message_obj=SimpleNamespace(raw_message=data),
            bot=client,
            get_platform_name=lambda: platform_name,
            get_platform_id=lambda: platform_id,
        )

    def _restore_client(self, platform_id):
        state = self._patched.pop(platform_id, None)
        if state is None:
            return
        for connection, _, owned_parsers in state["connections"].values():
            parser_map = getattr(connection, "parser", None)
            if not isinstance(parser_map, dict):
                continue
            for name, parser in owned_parsers.items():
                if parser_map.get(name) is parser:
                    parser_map.pop(name, None)
        client = state["client"]
        for name, handler in state["owned_handlers"].items():
            if getattr(client, name, None) is not handler:
                continue
            original = state["old_handlers"][name]
            if original is None:
                delattr(client, name)
            else:
                setattr(client, name, original)

    def _start_patch_task(self):
        if self._closed or (self._patch_task is not None and not self._patch_task.done()):
            return
        self._patch_task = asyncio.create_task(self._patch_until_ready())

    def start(self):
        self._start_patch_task()

    async def _patch_until_ready(self):
        for _ in range(60):
            if self._closed:
                return
            await self.patch_platforms_once()
            if not self._needs_retry():
                return
            await asyncio.sleep(2)
        logger.warning("[Geetest Verify] 等待 QQ 官方成员事件连接超时，请重启 QQ 官方平台后重试")

    def _needs_retry(self):
        manager = getattr(self.plugin.context, "platform_manager", None)
        platforms = getattr(manager, "platform_insts", ()) or ()
        for platform in platforms:
            try:
                if platform.meta().name not in {"qq_official", "qq_official_webhook"}:
                    continue
            except Exception:
                continue
            client = getattr(platform, "client", None)
            if client is None:
                return True
            if self._connections(platform, client) == (None, None):
                return True
            state = next((item for item in self._patched.values() if item["client"] is client), None)
            if state is None or not state["connections"]:
                return True
        return False

    async def close(self):
        self._closed = True
        if self._patch_task is not None:
            self._patch_task.cancel()
            await asyncio.gather(self._patch_task, return_exceptions=True)
            self._patch_task = None
        for platform_id in list(self._patched):
            self._restore_client(platform_id)
        current = asyncio.current_task()
        tasks = [task for task in self._tasks if task is not current and not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._seen_event_ids.clear()
        self._seen_event_order.clear()
        for key in list(self._class_keys):
            record = _CLASS_PARSERS[key]
            record["users"] -= 1
            if record["users"] == 0:
                state_class, parser_name = key
                if getattr(state_class, parser_name, None) is record["parser"]:
                    delattr(state_class, parser_name)
                del _CLASS_PARSERS[key]
        self._class_keys.clear()
