import importlib
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch


REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_NAME = REPO_ROOT.name


def _install_runtime_stubs():
    try:
        importlib.import_module("aiohttp")
    except ModuleNotFoundError:
        aiohttp = ModuleType("aiohttp")
        aiohttp.ClientSession = object
        aiohttp.ClientError = Exception
        sys.modules.setdefault("aiohttp", aiohttp)

    try:
        importlib.import_module("aiosqlite")
    except ModuleNotFoundError:
        aiosqlite = ModuleType("aiosqlite")
        aiosqlite.Connection = object
        aiosqlite.Row = object
        sys.modules.setdefault("aiosqlite", aiosqlite)

    try:
        importlib.import_module("astrbot.api.event")
        importlib.import_module("astrbot.api.star")
        importlib.import_module("astrbot.core.config.default")
        return
    except ModuleNotFoundError:
        pass

    astrbot = ModuleType("astrbot")
    astrbot.__path__ = []
    astrbot_api = ModuleType("astrbot.api")
    astrbot_api.__path__ = []
    astrbot_event = ModuleType("astrbot.api.event")
    astrbot_star = ModuleType("astrbot.api.star")
    astrbot_core = ModuleType("astrbot.core")
    astrbot_core.__path__ = []
    astrbot_config = ModuleType("astrbot.core.config")
    astrbot_config.__path__ = []
    astrbot_default = ModuleType("astrbot.core.config.default")

    class EventMessageType:
        GROUP_MESSAGE = "GROUP_MESSAGE"

    class Filter:
        @staticmethod
        def event_message_type(*args, **kwargs):
            return lambda func: func

        @staticmethod
        def command(*args, **kwargs):
            return lambda func: func

    Filter.EventMessageType = EventMessageType
    Filter.on_platform_loaded = staticmethod(Filter.event_message_type)

    class AstrMessageEvent:
        pass

    class Context:
        pass

    class Star:
        def __init__(self, context=None):
            self.context = context

    class StarTools:
        @staticmethod
        def get_data_dir(_name):
            return REPO_ROOT / ".test-data"

    def register(*args, **kwargs):
        return lambda cls: cls

    logger = logging.getLogger("astrbot-test")
    astrbot_api.logger = logger
    astrbot_api.AstrBotConfig = dict
    astrbot_event.filter = Filter()
    astrbot_event.AstrMessageEvent = AstrMessageEvent
    astrbot_star.Context = Context
    astrbot_star.Star = Star
    astrbot_star.StarTools = StarTools
    astrbot_star.register = register
    astrbot_default.VERSION = "test"

    astrbot.api = astrbot_api
    astrbot.core = astrbot_core
    astrbot_api.event = astrbot_event
    astrbot_api.star = astrbot_star
    astrbot_core.config = astrbot_config
    astrbot_config.default = astrbot_default

    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = astrbot_api
    sys.modules["astrbot.api.event"] = astrbot_event
    sys.modules["astrbot.api.star"] = astrbot_star
    sys.modules["astrbot.core"] = astrbot_core
    sys.modules["astrbot.core.config"] = astrbot_config
    sys.modules["astrbot.core.config.default"] = astrbot_default


_install_runtime_stubs()
sys.path.insert(0, str(REPO_ROOT.parent))

plugin_main = importlib.import_module(f"{PACKAGE_NAME}.main")
platform_module = importlib.import_module(f"{PACKAGE_NAME}.platform.platform")
Plugin = plugin_main.GroupGeetestVerifyPlugin


def make_event(raw):
    return SimpleNamespace(
        message_obj=SimpleNamespace(raw_message=raw),
        bot=SimpleNamespace(),
    )


def build_plugin(platform="aiocqhttp", role_result=True, enabled=True):
    plugin = object.__new__(Plugin)
    group_config = {
        "enabled": enabled,
        "enable_level_verify": False,
        "min_qq_level": 20,
        "verify_delay": 0,
        "verification_timeout": 300,
    }

    plugin._tasks = {}
    plugin._get_platform = Mock(return_value=platform)
    plugin._get_group_id = Mock(return_value=123)
    plugin._get_group_config = Mock(return_value=group_config)
    plugin._is_current_bot_group_admin = AsyncMock(return_value=role_result)
    plugin._generate_math_problem = Mock(return_value=("1 + 1 = ?", 2))
    plugin._format_user_mention = Mock(return_value="[CQ:at,qq=20001]")
    plugin._get_user_level = AsyncMock(return_value=0)
    plugin._send_group_message = AsyncMock()
    plugin._start_verification_process = AsyncMock()
    plugin.db = SimpleNamespace(
        get_cached=Mock(return_value=None),
        set=AsyncMock(),
    )
    return plugin


class NewMemberPermissionFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_qq_member_dispatch(self):
        plugin = build_plugin('qq_official')
        del plugin._get_group_id, plugin._get_platform
        class Connection:
            def __init__(self):
                self.parser = {}
                self._dispatch = lambda name, data: client.ws_dispatch(name, data)

        connection = Connection()
        client = SimpleNamespace(_connection=connection, intents=1 << 25)
        meta = SimpleNamespace(name='qq_official', id='bot1')
        adapter = SimpleNamespace(meta=lambda: meta, client=client)
        plugin.context = SimpleNamespace(platform_manager=SimpleNamespace(platform_insts=[adapter]), get_config=lambda umo: {})
        plugin.qq_members = plugin_main.QQMemberEvents(plugin)
        plugin._process_member_decrease = AsyncMock()
        dispatch_tasks = []

        def dispatch(name, data):
            task = plugin_main.asyncio.create_task(getattr(client, f'on_{name}')(data))
            dispatch_tasks.append(task)

        client.ws_dispatch = dispatch
        self.addAsyncCleanup(plugin.qq_members.close)
        await plugin.on_platform_loaded()
        await plugin.on_platform_loaded()
        self.assertTrue(client.intents & (1 << 24))
        payload = {'id': 'join1', 't': 'GROUP_MEMBER_ADD', 'd': {'group_openid': 'group-id', 'member_openid': 'member-id'}}
        with patch.object(plugin_main.asyncio, 'sleep', new=AsyncMock()):
            for _ in range(2):
                connection.parser['group_member_add'](payload)
            await plugin_main.asyncio.gather(*dispatch_tasks)
        plugin._start_verification_process.assert_awaited_once()
        event, uid, gid = plugin._start_verification_process.await_args.args[:3]
        self.assertEqual((uid, gid), ('member-id', 'group-id'))
        self.assertIs(event.bot, client)
        connection.parser['group_member_remove'](
            {'id': 'leave1', 'd': {'group_openid': 'group-id', 'member_openid': 'member-id'}}
        )
        await plugin_main.asyncio.gather(*dispatch_tasks[2:])
        plugin._process_member_decrease.assert_awaited_once()
        await plugin.qq_members.close()
        self.assertEqual(connection.parser, {})

    async def test_math_keyboard_is_limited_to_target_user(self):
        plugin = build_plugin('qq_official')
        plugin.context = SimpleNamespace(get_platform=lambda _name: SimpleNamespace(get_client=lambda: SimpleNamespace(
            api=SimpleNamespace(post_group_message=AsyncMock())
        )))
        state = {'status': 'pending', 'verify_method': 'math', 'answer': 2}
        plugin.db.get_cached = Mock(return_value=state)
        event = make_event({'d': {'author': {'member_openid': 'member-id'}}})
        event.get_platform_name = lambda: 'qq_official'
        plugin._get_raw_value = platform_module.PlatformMixin._get_raw_value.__get__(plugin)
        plugin._math_choices = lambda answer: [1, 2, 3, 4]
        plugin._format_user_mention = Mock(return_value='target')
        plugin.new_member_prompt = '{at_user} {timeout} {question}'
        plugin._start_verification_process = plugin_main.VerifyMixin._start_verification_process.__get__(plugin)
        plugin._get_group_config = Mock(return_value={'verification_timeout': 300, 'max_wrong_answers': 5})
        plugin._tasks = {}
        plugin._timeout_kick = AsyncMock()
        plugin.db.set = AsyncMock()
        plugin.db.update_field = AsyncMock()
        plugin._send_qq_math_keyboard = AsyncMock()

        await plugin._start_verification_process(event, 'member-id', 'group-id')

        keyboard_choices = plugin._send_qq_math_keyboard.await_args.args[3]
        self.assertEqual(sorted(keyboard_choices.values()), [1, 2, 3, 4])
        self.assertEqual(len(set(keyboard_choices)), 4)

    async def test_math_keyboard_http_payload(self):
        plugin = object.__new__(Plugin)
        response = AsyncMock()
        response.__aenter__.return_value.status = 200
        request = Mock(return_value=response)
        http = SimpleNamespace(check_session=AsyncMock(), is_sandbox=False,
                               _session=SimpleNamespace(request=request), _headers={})
        api = SimpleNamespace(_http=http, post_group_message=AsyncMock())
        plugin.context = SimpleNamespace(get_platform=lambda name: SimpleNamespace(
            get_client=lambda: SimpleNamespace(api=api)))
        event = make_event({'member_openid': 'member', '_event_id': 'join-event'})
        await plugin._send_qq_math_keyboard(event, 'group/id', 'solve', {'gv:test': 1}, uid='member')
        args = request.call_args.kwargs
        self.assertEqual(args['method'], 'POST')
        self.assertEqual(args['url'], 'https://api.bot.qq.com/v2/groups/group%2Fid/messages')
        payload = args['json']
        self.assertEqual(payload['event_id'], 'join-event')
        self.assertIn(payload['msg_seq'], range(1, 10000))
        button = payload['keyboard']['content']['rows'][0]['buttons'][0]
        self.assertEqual(button['action']['permission'], {'type': 0, 'specify_user_ids': ['member']})
        api.post_group_message.assert_not_awaited()

    async def test_math_keyboard_reverify_http_400_retries_without_reply_ids(self):
        plugin = object.__new__(Plugin)
        response = AsyncMock()
        response.__aenter__.return_value.status = 400
        response.__aenter__.return_value.json.return_value = {'code': 12345}
        request = Mock(return_value=response)
        http = SimpleNamespace(check_session=AsyncMock(), is_sandbox=False,
                               _session=SimpleNamespace(request=request), _headers={})
        api = SimpleNamespace(_http=http, post_group_message=AsyncMock())
        plugin.context = SimpleNamespace(get_platform=lambda name: SimpleNamespace(
            get_client=lambda: SimpleNamespace(api=api)))
        event = make_event({'author': {'member_openid': 'admin'}, 'id': 'command'})
        with self.assertLogs(level='WARNING') as logs:
            await plugin._send_qq_math_keyboard(event, 'group', 'solve', {'gv:test': 1}, uid='target')
        self.assertIn('12345', str(logs.output))
        payload = request.call_args.kwargs['json']
        self.assertEqual(payload['msg_id'], 'command')
        api.post_group_message.assert_awaited_once_with(
            group_openid='group', msg_type=2, markdown={'content': 'solve'}, keyboard=payload['keyboard'])
        button = payload['keyboard']['content']['rows'][0]['buttons'][0]
        self.assertEqual(button['action']['permission']['specify_user_ids'], ['target'])

    async def test_math_keyboard_uses_callback_buttons_for_target_user(self):
        plugin = object.__new__(Plugin)
        api = SimpleNamespace(post_group_message=AsyncMock())
        plugin.context = SimpleNamespace(get_platform=lambda _name: SimpleNamespace(
            get_client=lambda: SimpleNamespace(api=api)
        ))
        plugin._get_raw_value = platform_module.PlatformMixin._get_raw_value.__get__(plugin)
        event = make_event({'d': {'author': {'member_openid': 'admin-id'},
                                  'id': 'command-id', 'event_id': 'outer-event'}})
        choices = {'gv:one': 1, 'gv:two': 2}

        await plugin_main.VerifyMixin._send_qq_math_keyboard(
            plugin, event, 'group-id', 'solve this', choices, uid='member-id'
        )

        self.assertEqual(api.post_group_message.await_args.kwargs['msg_id'], 'command-id')
        self.assertNotIn('event_id', api.post_group_message.await_args.kwargs)
        keyboard = api.post_group_message.await_args.kwargs['keyboard']['content']['rows'][0]['buttons']
        self.assertEqual([button['action']['type'] for button in keyboard], [1, 1])
        self.assertEqual([button['render_data']['style'] for button in keyboard], [1, 1])
        self.assertEqual([button['action']['permission']['type'] for button in keyboard], [0, 0])
        self.assertEqual(
            [button['action']['permission']['specify_user_ids'] for button in keyboard],
            [['member-id'], ['member-id']],
        )
        self.assertEqual([button['action']['data'] for button in keyboard], list(choices))
        for button in keyboard:
            self.assertEqual(set(button['action']), {'type', 'permission', 'data', 'unsupport_tips'})

    async def test_geetest_prompt_sends_link_without_keyboard(self):
        plugin = build_plugin('qq_official')
        api = SimpleNamespace(post_group_message=AsyncMock())
        plugin.context = SimpleNamespace(get_platform=lambda _name: SimpleNamespace(
            get_client=lambda: SimpleNamespace(api=api)
        ))
        plugin.api_key = 'configured'
        plugin._create_geetest_verify = AsyncMock(return_value='https://example.test/verify')
        plugin._format_user_mention = Mock(return_value='target')
        plugin.geetest_new_member_prompt = '{at_user} {timeout} {url}'
        plugin._start_verification_process = plugin_main.VerifyMixin._start_verification_process.__get__(plugin)
        plugin._get_group_config = Mock(return_value={
            'verification_timeout': 300, 'max_wrong_answers': 5, 'enable_geetest_verify': True
        })
        plugin._tasks = {}
        plugin._timeout_kick = AsyncMock()
        plugin.db.get_cached = Mock(return_value={'status': 'pending'})
        plugin.db.set = AsyncMock()
        plugin.db.update_field = AsyncMock()
        del plugin._send_group_message

        event = make_event({'d': {'author': {'member_openid': 'member-id'}}})
        await plugin._start_verification_process(event, 'member-id', 'group-id')

        api.post_group_message.assert_awaited_once_with(
            group_openid='group-id', msg_type=2,
            markdown={'content': 'target 5 [点击此处进行验证](https://example.test/verify)'}
        )

    async def test_math_keyboard_callback_acks_interaction_id_and_uses_existing_answer_flow(self):
        plugin = build_plugin('qq_official')
        state = {
            'status': 'pending',
            'verify_method': 'math',
            'qq_choices': {'gv:valid': 2},
        }
        plugin.db = SimpleNamespace(
            get_cached=Mock(side_effect=lambda key: state if key == 'group-id:member-id' else None)
        )
        plugin._get_raw_value = platform_module.PlatformMixin._get_raw_value.__get__(plugin)
        plugin._process_verification_message = AsyncMock()
        api = SimpleNamespace(on_interaction_result=AsyncMock())
        client = SimpleNamespace(api=api)
        handler = plugin_main.QQMemberEvents(plugin)
        self.addAsyncCleanup(handler.close)
        item = SimpleNamespace(
            id='interaction-id', event_id='outer-event-id',
            group_openid='group-id', group_member_openid='member-id',
            data=SimpleNamespace(resolved=SimpleNamespace(button_data='gv:valid')),
        )

        handled = await handler._handle_click('bot-id', client, 'qq_official', item)

        self.assertTrue(handled)
        api.on_interaction_result.assert_awaited_once_with('interaction-id', 0)
        plugin._process_verification_message.assert_awaited_once()
        self.assertEqual(plugin._process_verification_message.await_args.args[0].message_str, '2')
        raw = plugin._process_verification_message.await_args.args[0].message_obj.raw_message
        self.assertEqual(raw['_event_id'], 'outer-event-id')

    async def test_math_keyboard_denial_http_status(self):
        response = AsyncMock()
        response.__aenter__.return_value.status = 204
        request = Mock(return_value=response)
        http = SimpleNamespace(check_session=AsyncMock(), is_sandbox=True,
                               _session=SimpleNamespace(request=request), _headers={})
        api = SimpleNamespace(_http=http)
        deny = plugin_main.QQMemberEvents._deny_click
        self.assertEqual(await deny(api, 'test/id'), 204)
        request.assert_called_once_with(method='PUT', url='https://sandbox.api.bot.qq.com/interactions/test%2Fid',
                                        headers={}, json={'code': 4}, allow_redirects=False)
        response.__aenter__.return_value.status = 403
        with self.assertRaisesRegex(RuntimeError, '403'):
            await deny(api, 'test/id')

    async def test_math_keyboard_callback_rejects_other_user_and_stale_token(self):
        plugin = build_plugin('qq_official')
        state = {
            'status': 'pending',
            'verify_method': 'math',
            'qq_choices': {'gv:valid': 2},
        }
        plugin.db = SimpleNamespace(
            get_cached=Mock(side_effect=lambda key: state if key == 'group-id:member-id' else None)
        )
        plugin._get_raw_value = platform_module.PlatformMixin._get_raw_value.__get__(plugin)
        plugin._process_verification_message = AsyncMock()
        api = SimpleNamespace(on_interaction_result=AsyncMock())
        handler = plugin_main.QQMemberEvents(plugin)

        for event_id, user_id, token in (
            ('other-user', 'member-other', 'gv:valid'),
            ('stale-token', 'member-id', 'gv:stale'),
        ):
            item = {
                'event_id': event_id,
                'group_openid': 'group-id',
                'group_member_openid': user_id,
                'data': {'resolved': {'button_data': token}},
            }
            await handler._handle_click(
                'bot-id', SimpleNamespace(api=api), 'qq_official', item
            )

        self.assertEqual(
            api.on_interaction_result.await_args_list,
            [call('other-user', 4), call('stale-token', 4)],
        )
        plugin._process_verification_message.assert_not_awaited()
        self.assertEqual(state['qq_choices'], {'gv:valid': 2})


class NumericIdMappingTests(unittest.IsolatedAsyncioTestCase):
    async def test_mapping_is_numeric_unique_and_persistent(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "verify_states.db"
            db = plugin_main.VerifyStateDB(db_path)
            await db.init()

            host = SimpleNamespace(db=db)
            group_id = await platform_module.GeetestAPIMixin._backend_identifier(
                host, "group", "group-openid"
            )
            same_group_id = await platform_module.GeetestAPIMixin._backend_identifier(
                host, "group", "group-openid"
            )
            other_group_id = await platform_module.GeetestAPIMixin._backend_identifier(
                host, "group", "another-group-openid"
            )
            user_id = await platform_module.GeetestAPIMixin._backend_identifier(
                host, "user", "member-openid"
            )

            self.assertRegex(group_id, r"^\d{64}$")
            self.assertEqual(group_id, same_group_id)
            self.assertNotEqual(group_id, other_group_id)
            self.assertNotEqual(group_id, user_id)
            self.assertEqual(
                await platform_module.GeetestAPIMixin._backend_identifier(host, "group", "12345"),
                "12345",
            )

            await db.close()
            db = plugin_main.VerifyStateDB(db_path)
            await db.init()
            host.db = db
            self.assertEqual(
                await platform_module.GeetestAPIMixin._backend_identifier(
                    host, "group", "group-openid"
                ),
                group_id,
            )
            await db.close()

    async def test_qq_official_mention_is_sent_as_markdown(self):
        plugin = object.__new__(Plugin)
        plugin._get_platform = Mock(return_value="qq_official")
        api = SimpleNamespace(post_group_message=AsyncMock())
        client = SimpleNamespace(api=api)
        plugin.context = SimpleNamespace(
            get_platform=Mock(return_value=SimpleNamespace(get_client=Mock(return_value=client)))
        )
        message = '请完成验证 <qqbot-at-user id="member-openid" />'

        await platform_module.PlatformMixin._send_group_message(plugin, None, "group-openid", message)

        api.post_group_message.assert_awaited_once_with(
            group_openid="group-openid",
            msg_type=2,
            markdown={"content": message},
        )

    async def test_qq_official_plain_message_remains_text(self):
        plugin = object.__new__(Plugin)
        plugin._get_platform = Mock(return_value="qq_official")
        api = SimpleNamespace(post_group_message=AsyncMock())
        client = SimpleNamespace(api=api)
        plugin.context = SimpleNamespace(
            get_platform=Mock(return_value=SimpleNamespace(get_client=Mock(return_value=client)))
        )

        await platform_module.PlatformMixin._send_group_message(plugin, None, "group-openid", "验证已通过")

        api.post_group_message.assert_awaited_once_with(
            group_openid="group-openid",
            msg_type=0,
            content="验证已通过",
        )

    def test_qq_official_mention_is_read_from_astrbot_message_chain(self):
        plugin = build_plugin(platform="qq_official")
        target_openid = "6A58C2F2EEF6510BCE77270B9C4860D1"
        event = SimpleNamespace(
            message_obj=SimpleNamespace(
                raw_message=SimpleNamespace(raw_data={"mentions": []}),
                message=[SimpleNamespace(qq=target_openid)],
            ),
        )

        target_id = plugin._get_mentioned_user_id(event, event.message_obj.raw_message)

        self.assertEqual(target_id, target_openid)

    async def test_disabled_group_does_not_query_bot_role(self):
        plugin = build_plugin(enabled=False)
        event = make_event({"group_id": 123, "user_id": 20001})

        await plugin._process_new_member(event)

        plugin._is_current_bot_group_admin.assert_not_awaited()
        plugin.db.get_cached.assert_not_called()
        plugin._start_verification_process.assert_not_awaited()

    async def test_member_bot_returns_before_any_verification_side_effect(self):
        plugin = build_plugin(role_result=False)
        event = make_event({"group_id": 123, "user_id": 20001})

        await plugin._process_new_member(event)

        plugin._is_current_bot_group_admin.assert_awaited_once_with(event, 123)
        plugin.db.get_cached.assert_not_called()
        plugin._get_user_level.assert_not_awaited()
        plugin._send_group_message.assert_not_awaited()
        plugin._start_verification_process.assert_not_awaited()
        self.assertEqual(plugin._tasks, {})

    async def test_admin_bot_reaches_existing_verification_flow(self):
        plugin = build_plugin(role_result=True)
        event = make_event({"group_id": 123, "user_id": 20001})

        with patch.object(plugin_main.asyncio, "sleep", new=AsyncMock()):
            await plugin._process_new_member(event)

        plugin.db.get_cached.assert_called_once_with("123:20001")
        plugin._start_verification_process.assert_awaited_once()
        self.assertEqual(
            plugin._start_verification_process.await_args.args[:3],
            (event, "20001", 123),
        )

    async def test_unknown_role_is_fail_open(self):
        plugin = build_plugin(role_result=None)
        event = make_event({"group_id": 123, "user_id": 20001})

        with patch.object(plugin_main.asyncio, "sleep", new=AsyncMock()):
            await plugin._process_new_member(event)

        plugin._start_verification_process.assert_awaited_once()

    async def test_telegram_does_not_query_qq_role(self):
        plugin = build_plugin(platform="telegram", role_result=False)
        event = make_event({"new_chat_members": [{"id": 20001}]})

        with patch.object(plugin_main.asyncio, "sleep", new=AsyncMock()):
            await plugin._process_new_member(event)

        plugin._is_current_bot_group_admin.assert_not_awaited()
        plugin._start_verification_process.assert_awaited_once()

    async def test_member_and_admin_pair_only_admin_starts(self):
        plugin = build_plugin()
        plugin._is_current_bot_group_admin.side_effect = [False, True]
        event_a = make_event({"group_id": 123, "user_id": 20001})
        event_b = make_event({"group_id": 123, "user_id": 20001})

        with patch.object(plugin_main.asyncio, "sleep", new=AsyncMock()):
            await plugin._process_new_member(event_a)
            await plugin._process_new_member(event_b)

        self.assertEqual(plugin._start_verification_process.await_count, 1)

    async def test_two_admin_bots_are_not_deduplicated_by_this_change(self):
        plugin = build_plugin()
        plugin._is_current_bot_group_admin.side_effect = [True, True]
        event_a = make_event({"group_id": 123, "user_id": 20001})
        event_b = make_event({"group_id": 123, "user_id": 20001})

        with patch.object(plugin_main.asyncio, "sleep", new=AsyncMock()):
            await plugin._process_new_member(event_a)
            await plugin._process_new_member(event_b)

        self.assertEqual(plugin._start_verification_process.await_count, 2)

    async def test_platform_layer_logs_api_failure_and_fails_open(self):
        plugin = build_plugin()
        del plugin._is_current_bot_group_admin
        event = make_event({"group_id": 123, "self_id": 10001})

        with patch.object(
            platform_module,
            "query_current_bot_group_role",
            new=AsyncMock(side_effect=RuntimeError("api unavailable")),
        ):
            with self.assertLogs(platform_module.logger, level="WARNING") as logs:
                result = await plugin._is_current_bot_group_admin(event, 123)

        self.assertIsNone(result)
        self.assertTrue(any("RuntimeError" in message for message in logs.output))


if __name__ == "__main__":
    unittest.main()
