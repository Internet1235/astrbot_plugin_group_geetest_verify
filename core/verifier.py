import asyncio
import random
import logging
import secrets
from typing import Tuple
from urllib.parse import quote

logger = logging.getLogger(__name__)


class VerifyMixin:
    """验证流程相关方法：数学题生成、验证流程启动、超时踢出、等级查询、权限检查"""

    @staticmethod
    def _math_choices(answer: int) -> list[int]:
        choices = random.sample([value for value in range(101) if value != answer], 3)
        choices.append(answer)
        random.shuffle(choices)
        return choices

    def _generate_math_problem(self) -> Tuple[str, int]:
        """生成一个100以内的加减法问题"""
        op_type = random.choice(['add', 'sub'])
        if op_type == 'add':
            num1 = random.randint(0, 100)
            num2 = random.randint(0, 100 - num1)
            answer = num1 + num2
            question = f"{num1} + {num2} = ?"
            return question, answer
        else:
            num1 = random.randint(1, 100)
            num2 = random.randint(0, num1)
            answer = num1 - num2
            question = f"{num1} - {num2} = ?"
            return question, answer

    async def _start_verification_process(self, event, uid: str, gid: int | str, question: str = None, answer: int = None, is_new_member: bool = True, group_config: dict = None):
        """为用户启动或重启验证流程。question/answer 仅在数学题模式下使用，若未提供则自动生成。"""
        state_key = f"{gid}:{uid}"

        if group_config is None:
            group_config = self._get_group_config(gid)

        old_task = self._tasks.get(state_key)
        if old_task and not old_task.done():
            old_task.cancel()

        task = asyncio.create_task(self._timeout_kick(uid, gid, group_config["verification_timeout"], event))
        self._tasks[state_key] = task

        # 决定验证方式：极验优先，回退到数学题
        use_geetest = bool(group_config.get("enable_geetest_verify")) and bool(self.api_key)
        verify_method = "geetest" if use_geetest else "math"

        if is_new_member:
            await self.db.set(state_key, {
                "status": "pending",
                "question": question,
                "answer": answer,
                "wrong_count": 0,
                "verify_method": verify_method,
                "max_wrong_answers": group_config["max_wrong_answers"]
            })
        else:
            existing = self.db.get_cached(state_key) or {}
            wrong_count = existing.get("wrong_count", 0)
            await self.db.set(state_key, {
                "status": "pending",
                "question": question,
                "answer": answer,
                "wrong_count": wrong_count,
                "verify_method": verify_method,
                "max_wrong_answers": group_config["max_wrong_answers"]
            })

        at_user = self._format_user_mention(event, uid)
        timeout_minutes = group_config["verification_timeout"] // 60

        if use_geetest:
            try:
                verify_url = await self._create_geetest_verify(gid, uid)
                if verify_url:
                    await self.db.update_field(state_key, "verify_method", "geetest")
                    qq_markdown = self._get_platform(event) == 'qq_official'
                    if qq_markdown:
                        verify_url = f'[点击此处进行验证]({verify_url})'
                    if is_new_member:
                        prompt_message = self.geetest_new_member_prompt.format(at_user=at_user, timeout=timeout_minutes, url=verify_url)
                    else:
                        current_state = self.db.get_cached(state_key) or {}
                        wrong_count = current_state.get("wrong_count", 0)
                        remaining_attempts = group_config["max_wrong_answers"] - wrong_count
                        prompt_message = self.geetest_wrong_code_prompt.format(at_user=at_user, url=verify_url, remaining=remaining_attempts)
                    await self._send_group_message(event, gid, prompt_message, qq_markdown=qq_markdown)
                    logger.info(f"[Geetest Verify] 用户 {uid} 在群 {gid} 已发送极验验证链接")
                    return
            except Exception as e:
                logger.warning(f"[Geetest Verify] 调用极验 API 失败: {e}，回退到算术验证")

        # 数学题模式：若未提供题目则自动生成
        if not question or answer is None:
            question, answer = self._generate_math_problem()
            await self.db.update_field(state_key, "question", question)
            await self.db.update_field(state_key, "answer", answer)

        await self.db.update_field(state_key, "verify_method", "math")
        logger.info(f"[Geetest Verify] 用户 {uid} 在群 {gid} 使用数学题验证，问题: {question} (答案: {answer})")

        if is_new_member:
            prompt_message = self.new_member_prompt.format(at_user=at_user, timeout=timeout_minutes, question=question)
        else:
            current_state = self.db.get_cached(state_key) or {}
            wrong_count = current_state.get("wrong_count", 0)
            remaining_attempts = group_config["max_wrong_answers"] - wrong_count
            prompt_message = self.wrong_answer_prompt.format(at_user=at_user, question=question, remaining=remaining_attempts)

        if self._get_platform(event) == "qq_official":
            choices = self._math_choices(answer)
            current_state = self.db.get_cached(state_key) or {}
            current_state["qq_choices"] = {
                f"gv:{random.getrandbits(64):016x}": choice for choice in choices
            }
            await self.db.set(state_key, current_state)
            await self._send_qq_math_keyboard(event, gid, prompt_message, current_state["qq_choices"], uid=uid)
        else:
            await self._send_group_message(event, gid, prompt_message)

    async def _send_qq_math_keyboard(self, event, gid, message: str, choices: dict[str, int], *, uid):
        client = self.context.get_platform("qq_official").get_client()
        raw = event.message_obj.raw_message
        value = self._get_raw_value
        data = value(raw, 'd') or raw
        msg_id = value(data, 'id') if value(data, 'author') else None
        if not uid:
            raise ValueError('QQ 数学按钮缺少目标成员 OpenID')
        event_id = (value(raw, 'event_id') or value(raw, '_event_id') or
                    value(data, '_event_id') or value(data, 'event_id'))
        buttons = [
            {
                "id": f"answer-{index}",
                "render_data": {"label": str(answer), "visited_label": str(answer), "style": 1},
                "action": {
                    "type": 1,
                    "permission": {"type": 0, "specify_user_ids": [str(uid)]},
                    "data": token,
                    "unsupport_tips": "请更新 QQ 客户端后点击按钮作答",
                },
            }
            for index, (token, answer) in enumerate(choices.items())
        ]
        keyboard = {"content": {"rows": [{"buttons": buttons}]}}
        payload = {
            'msg_type': 2, 'markdown': {'content': message}, 'keyboard': keyboard,
            'msg_seq': secrets.randbelow(9999) + 1,
        }
        if msg_id:
            payload['msg_id'] = str(msg_id)
        elif event_id:
            payload['event_id'] = str(event_id)
        http = getattr(client.api, '_http', None)
        if not hasattr(http, 'check_session') or not hasattr(http, 'is_sandbox'):
            await client.api.post_group_message(group_openid=str(gid), **payload)
            return
        await http.check_session()
        host = 'sandbox.api.bot.qq.com' if http.is_sandbox else 'api.bot.qq.com'
        url = f'https://{host}/v2/groups/{quote(str(gid), safe="")}/messages'
        async with http._session.request(
            method='POST', url=url, headers=http._headers, json=payload,
            timeout=10, allow_redirects=False,
        ) as response:
            if 200 <= response.status < 300:
                return
            try:
                error = await response.json(content_type=None)
            except ValueError:
                error = {}
            code = error.get('code') if isinstance(error, dict) else None
            logger.warning('[Geetest Verify] QQ 数学卡片 HTTP %s，业务码=%s', response.status, code)
            if response.status != 400:
                raise RuntimeError(f'QQ 数学卡片发送失败 HTTP {response.status}')
        await client.api.post_group_message(
            group_openid=str(gid), msg_type=2, markdown=payload['markdown'], keyboard=keyboard
        )

    async def _timeout_kick(self, uid: str, gid: int | str, timeout: int = None, event = None):
        """处理超时踢出的协程"""
        group_config = self._get_group_config(gid)

        if timeout is None:
            timeout = group_config["verification_timeout"]

        if event is None:
            try:
                platform_client = self.context.get_platform("aiocqhttp").get_client()
                platform = "aiocqhttp"
            except Exception:
                logger.error(f"[Geetest Verify] 无法获取平台客户端，踢出流程中断 (用户 {uid})")
                return
        else:
            platform = self._get_platform(event)
            try:
                platform_client = self.context.get_platform(platform).get_client()
            except Exception as e:
                logger.error(f"[Geetest Verify] 无法获取平台客户端 {platform}，踢出流程中断 (用户 {uid}): {e}")
                return

        async def send_timeout_message(message: str, action: str):
            """发送超时流程消息，失败不阻断后续踢人。"""
            if not message:
                return
            try:
                if platform == "aiocqhttp":
                    if hasattr(platform_client, "api"):
                        await platform_client.api.call_action("send_group_msg", group_id=gid, message=message)
                    else:
                        await platform_client.call_action("send_group_msg", group_id=gid, message=message)
                elif platform == "qq_official":
                    await self._send_group_message(event, gid, message)
                else:
                    if hasattr(platform_client, "call_action"):
                        await platform_client.call_action("send_message", chat_id=gid, text=message, parse_mode="Markdown")
                    else:
                        await platform_client.send_message(chat_id=gid, text=message, parse_mode="Markdown")
            except Exception as e:
                logger.warning(f"[Geetest Verify] {action}失败 (用户 {uid})，继续执行超时踢出流程: {e}")

        try:
            if timeout > 120:
                await asyncio.sleep(timeout - 60)

                state_key = f"{gid}:{uid}"
                if self.db.contains(state_key):
                    at_user = self._format_user_mention(event, uid) if event else f"[CQ:at,qq={uid}]"

                    current_state = self.db.get_cached(state_key) or {}
                    verify_method = current_state.get("verify_method", "geetest")

                    if verify_method == "geetest":
                        verify_url = await self._create_geetest_verify(gid, uid)

                        if verify_url:
                            reminder_msg = self.timeout_reminder_geetest.format(at_user=at_user, url=verify_url)
                            await send_timeout_message(reminder_msg, "发送极验超时提醒")
                            logger.info(f"[Geetest Verify] 用户 {uid} 验证剩余 1 分钟，已处理提醒发送")
                        else:
                            question, answer = self._generate_math_problem()
                            reminder_msg = self.timeout_reminder_math.format(at_user=at_user, question=question)
                            await send_timeout_message(reminder_msg, "发送数学题超时提醒")
                            if self.db.contains(state_key):
                                await self.db.update_field(state_key, "verify_method", "math")
                                await self.db.update_field(state_key, "question", question)
                                await self.db.update_field(state_key, "answer", answer)
                            logger.info(f"[Geetest Verify] 用户 {uid} 极验验证失败，已回退到数学题验证")
                    else:
                        question = current_state.get("question", "")
                        if not question:
                            question, answer = self._generate_math_problem()
                            if self.db.contains(state_key):
                                await self.db.update_field(state_key, "question", question)
                                await self.db.update_field(state_key, "answer", answer)

                        reminder_msg = self.timeout_reminder_math.format(at_user=at_user, question=question)
                        await send_timeout_message(reminder_msg, "发送数学题超时提醒")
                        logger.info(f"[Geetest Verify] 用户 {uid} 验证剩余 1 分钟，已处理数学题提醒发送")

            await asyncio.sleep(60)

            state_key = f"{gid}:{uid}"
            if not self.db.contains(state_key):
                return

            at_user = self._format_user_mention(event, uid) if event else f"[CQ:at,qq={uid}]"

            kick_delay = group_config.get("kick_delay", self.kick_delay)

            failure_msg = self.failure_message.format(at_user=at_user, countdown=kick_delay)
            await send_timeout_message(failure_msg, "发送超时踢出预告")

            await asyncio.sleep(kick_delay)

            if not self.db.contains(state_key):
                return

            try:
                await self._kick_member(event, gid, uid)
            except Exception as e:
                logger.error(f"[Geetest Verify] 踢出用户 {uid} 失败: {e}", exc_info=True)
                return

            logger.info(f"[Geetest Verify] 用户 {uid} 验证超时，已从群 {gid} 踢出")

            await self.db.delete(state_key)
            self._tasks.pop(state_key, None)

            try:
                kick_msg = self.kick_message.format(at_user=at_user)
                await send_timeout_message(kick_msg, "发送踢出通知消息")
            except Exception as e:
                logger.warning(f"[Geetest Verify] 发送踢出通知消息失败 (用户 {uid}): {e}")

        except asyncio.CancelledError:
            logger.info(f"[Geetest Verify] 踢出任务已取消 (用户 {uid})")
        except Exception as e:
            logger.error(f"[Geetest Verify] 踢出流程发生错误 (用户 {uid}): {e}")

    async def _get_user_level(self, uid: str) -> int:
        """获取用户QQ等级"""
        try:
            user_info = await self.context.get_platform("aiocqhttp").get_client().api.call_action("get_stranger_info", user_id=int(uid))
            logger.info(f"[Geetest Verify] 用户 {uid} 的API返回数据: {user_info}")

            qq_level = 0
            for key in user_info.keys():
                if key.lower() == "qqlevel":
                    qq_level = user_info[key]
                    break

            if qq_level == 0 and isinstance(user_info.get("data"), dict):
                for key in user_info["data"].keys():
                    if key.lower() == "qqlevel":
                        qq_level = user_info["data"][key]
                        break

            logger.info(f"[Geetest Verify] 用户 {uid} 的QQ等级为: {qq_level}")
            return qq_level
        except Exception as e:
            logger.error(f"[Geetest Verify] 获取用户 {uid} 的QQ等级失败: {e}")
            return 0

    async def _check_permission(self, event) -> bool:
        """检查用户权限（bot管理员、群主、管理员才可使用）"""
        platform = self._get_platform(event)
        raw_message = event.message_obj.raw_message

        if event.is_admin():
            logger.debug("用户为Bot管理员，跳过权限检查")
            return True

        if platform == "telegram":
            from_user = self._get_raw_value(raw_message, "from") or {}
            gid = self._get_group_id(platform, raw_message)
            if gid is None:
                logger.warning("[Geetest Verify] 无法获取群组 ID，权限检查失败")
                return False

            try:
                platform_client = self.context.get_platform(platform).get_client()
                chat_member = None
                if hasattr(platform_client, "call_action"):
                    chat_member = await platform_client.call_action("getChatMember", chat_id=gid, user_id=self._get_raw_value(from_user, "id"))
                else:
                    chat_member = await platform_client.get_chat_member(chat_id=gid, user_id=self._get_raw_value(from_user, "id"))

                status = self._get_raw_value(chat_member, "status", "member")
                if status in ["administrator", "creator"]:
                    logger.debug(f"用户为{status}，跳过权限检查")
                    return True
            except Exception as e:
                logger.warning(f"[Geetest Verify] 获取 Telegram 用户权限失败: {e}")
        else:
            sender_dict = self._get_raw_dict(raw_message) if raw_message else {}
            sender = sender_dict.get("sender", {}) if sender_dict else {}
            sender_role = sender.get("role", "member")
            if sender_role in ["admin", "owner"]:
                logger.debug(f"用户为{sender_role}，跳过权限检查")
                return True

        return False
