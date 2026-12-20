from typing import Any, Optional, Tuple, Type

from mautrix.util.config import BaseProxyConfig, ConfigUpdateHelper
from maubot import Plugin, MessageEvent
from maubot.handlers import command, web
from mautrix.types import EventType
from aiohttp.web import Request, Response, json_response, HTTPFound

import json
import datetime
import re

class Config(BaseProxyConfig):
    def do_update(self, helper: ConfigUpdateHelper) -> None:
        helper.copy("command_aliases")
        helper.copy("admin_token")
        helper.copy("ak_url")
        helper.copy("flow_id")
        helper.copy("allowed_users")
        helper.copy("disallowed_users")
        helper.copy("expiration")
        helper.copy("message")
        helper.copy("serve_web")
        helper.copy("group_admins")
        helper.copy("manageable_groups")

class Authentik(Plugin):
    async def start(self) -> None:
        await super().start()
        self.config.load_and_update()
        self.log.debug(f"DEBUG webapp served at {self.webapp_url}")
        
    @classmethod
    def get_config_class(cls) -> Type[BaseProxyConfig]:
        return Config

    def get_command(self) -> str:
        return self.config['command_aliases'][0]

    def is_alias(self, command: str) -> bool:
        return command in self.config["command_aliases"]

    async def can_manage(self, evt: MessageEvent) -> bool:
        if (
                (len(self.config["allowed_users"]) > 0 and evt.sender not in self.config["allowed_users"]) \
                        or \
                (len(self.config["disallowed_users"]) > 0 and evt.sender in self.config["disallowed_users"])
            ):
            await evt.respond("You don't have permission to manage invitations.")
            return False
        else:
            return True

    def set_api_endpoints(self) -> None:
        self.config["api_url"] = self.config["ak_url"] + "/api/v3/stages/invitation/invitations/"

    def ak_headers(self) -> dict:
        return {
            'Authorization': f"Bearer {self.config['admin_token']}",
            'Content-Type': 'application/json'
            }

    async def ak_request(self, method: str, path: str, **kwargs) -> Tuple[int, Any]:
        """Call the Authentik API at /api/v3/<path>. Returns (status, body), where body
        is parsed JSON when possible, otherwise raw text (None for empty responses)."""
        url = f"{self.config['ak_url']}/api/v3/{path}"
        async with self.http.request(method, url, headers=self.ak_headers(), **kwargs) as resp:
            status = resp.status
            text = await resp.text()
        if not text:
            return status, None
        try:
            return status, json.loads(text)
        except ValueError:
            return status, text

    async def can_manage_groups(self, evt: MessageEvent) -> bool:
        if evt.sender not in (self.config["group_admins"] or []):
            await evt.reply("You don't have permission to manage groups.")
            return False
        return True

    def resolve_manageable_group(self, group: str) -> Optional[str]:
        """Return the configured (canonical) group name if `group` is in manageable_groups
        (case-insensitive), else None."""
        for name in (self.config["manageable_groups"] or []):
            if name.lower() == group.lower():
                return name
        return None

    def to_ak_username(self, user: str) -> str:
        """Accept an Authentik username or a Matrix ID; a Matrix ID maps to its localpart.
        Matrix IDs from other homeservers are rejected (ValueError) so we never act on
        an unrelated local account that happens to share the localpart."""
        user = user.strip()
        if user.startswith("@") and ":" in user:
            localpart, server = user[1:].split(":", 1)
            own_server = str(self.client.mxid).split(":", 1)[1]
            if server != own_server:
                raise ValueError(f"`{user}` is not on this homeserver ({own_server}); "
                                 "use their Authentik username instead")
            return localpart
        return user

    async def is_privileged_group(self, group: dict) -> bool:
        """True if the group, or any ancestor (membership is inherited in Authentik),
        grants superuser."""
        seen = set()
        pending = [group]
        while pending:
            g = pending.pop()
            if g.get("pk") in seen:
                continue
            seen.add(g.get("pk"))
            if g.get("is_superuser"):
                return True
            parents = list(g.get("parents") or [])
            if g.get("parent"):
                parents.append(g["parent"])
            for parent_pk in parents:
                if parent_pk in seen:
                    continue
                status, body = await self.ak_request("GET", f"core/groups/{parent_pk}/")
                if status != 200 or not isinstance(body, dict):
                    raise LookupError(f"parent group lookup failed (HTTP {status})")
                pending.append(body)
        return False

    async def lookup_group(self, name: str) -> dict:
        status, body = await self.ak_request("GET", "core/groups/", params={"name": name})
        if status != 200 or not isinstance(body, dict):
            raise LookupError(f"group lookup failed (HTTP {status})")
        matches = [g for g in body.get("results", []) if g.get("name") == name]
        if len(matches) != 1:
            raise LookupError(f"group `{name}` not found in Authentik")
        return matches[0]

    async def lookup_user(self, username: str) -> dict:
        status, body = await self.ak_request("GET", "core/users/", params={"username": username})
        if status != 200 or not isinstance(body, dict):
            raise LookupError(f"user lookup failed (HTTP {status})")
        matches = [u for u in body.get("results", []) if u.get("username") == username]
        if len(matches) != 1:
            raise LookupError(f"user `{username}` not found in Authentik")
        return matches[0]

    def sanitize(self, username) -> str:
        sanitized_name = re.sub(r"[^a-zA-Z0-9]", '', username).lower()
        return sanitized_name

    @command.new(name=get_command, aliases=is_alias, help="Do things with the Authentik API", \
            require_subcommand=True)
    async def sso(self, evt: MessageEvent) -> None:
        pass

    @sso.subcommand("invite", help="Generate a new invitation link.")
    @command.argument("invitee", "invitee name", pass_raw=True, required=True)
    async def generate(self, evt: MessageEvent, invitee: str) -> None:
        await evt.mark_read()

        if not invitee:
            await evt.reply("please tell me who this invite is for")
            return

        if not await self.can_manage(evt):
            return

        invitee = self.sanitize(invitee)

        ex_date = datetime.datetime.strftime( \
                (datetime.datetime.now() + datetime.timedelta(days=self.config["expiration"])), \
                "%Y-%m-%dT%H:%M")
        self.log.debug(f"DEBUG ex_date is set to {ex_date}")
        try:
            status, resp_json = await self.ak_request("POST", "stages/invitation/invitations/", \
                    json={"name": invitee, "fixed_data": {"attributes.notes": f"invited by {evt.sender}"}, "expires": ex_date, "single_use": True,
                          "flow": self.config["flow_id"]})
            self.log.debug(f"DEBUG resp_json is: {resp_json}")
        except Exception as e:
            self.log.exception(e)
            await evt.respond(f"Uh oh! I couldn't reach your registration endpoint:<br /> \
                        <code>{e}</code>", allow_html=True)
            return None
        try:
            token = resp_json['pk']
            slug = resp_json['flow_obj']['slug']
        except Exception as e:
            await evt.respond(f"I got a bad response back, sorry, something is borked. \n\
                    {resp_json}")
            self.log.exception(e)
            return None

        if self.config['message']:
            msg = self.config["message"].format(token=token, ak_url=self.config['ak_url'],
                    slug=slug, expiration=self.config['expiration'])
        else:
            msg = '<br />'.join(
                [
                    f"Invitation link created!",
                    f"",
                    f"Your unique url for registering is:",
                    f"{self.config['ak_url']}/if/flow/{slug}/?itoken={token}",
                    f"This invite will expire in {self.config['expiration']} days.",
                    f"If it expires before use, you must request a new invitation."
                ])

        room_participants = await self.client.get_joined_members(evt.room_id)

        if len(room_participants) > 2:
            r = await evt.reply("imma slide in2 ur DMs", allow_html=True)

            try:
                new_room = await self.client.create_room(
                    invitees=[evt.sender],
                    is_direct=True,
                    initial_state=[
                        {
                            "type": str(EventType.ROOM_NAME), 
                            "content": {"name": f"{invitee} - account registration link"}
                        }
                    ]
                )
                self.log.debug(f"DM created with {evt.sender} for {invitee}")

            except Exception as e:
                self.log.error(e)
                await evt.respond("snap, something went wrong, no cap.", edits=r)
                return

            try:
                await self.client.send_notice(new_room, html=msg)
                self.log.debug(f"Message sent to {evt.sender} for {invitee}")
            except Exception as e:
                self.log.error(e)
                await evt.respond("snap, something went wrong, no cap.", edits=r)
        else:
            await evt.reply(msg, allow_html=True)

    @web.get("/")
    async def redirection(self, req: Request) -> Response:
        if not self.config.get("serve_web", False):
            return Response(text="Web interface is disabled", status=403)

        raise HTTPFound('/generate')

    @web.get("/generate")
    async def web_generate_form(self, req: Request) -> Response:
        if not self.config.get("serve_web", False):
            return Response(text="Web interface is disabled", status=403)
            
        sender = req.headers.get("X-authentik-username")
        if not sender:
            return Response(text="SSO authentication is required to use this endpoint", status=401)

        html = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <title>Generate Invitation Link</title>
            <meta name="authentik-username" content="{sender}">
            <style>
                body {{
                    font-family: Arial, sans-serif;
                    max-width: 800px;
                    margin: 20px auto;
                    padding: 0 20px;
                }}
                .form-group {{
                    margin-bottom: 20px;
                }}
                input[type="text"] {{
                    width: 50%;
                    padding: 8px;
                    margin-top: 5px;
                    border: 1px solid #ddd;
                    border-radius: 4px;
                }}
                button {{
                    background-color: #4CAF50;
                    color: white;
                    padding: 10px 20px;
                    border: none;
                    border-radius: 4px;
                    cursor: pointer;
                }}
                button:hover {{
                    background-color: #45a049;
                }}
                #result {{
                    margin-top: 20px;
                    padding: 15px;
                    border: 1px solid #ddd;
                    border-radius: 4px;
                    white-space: pre-wrap;
                    display: none;
                }}
                .error {{
                    color: #ff0000;
                    margin-top: 10px;
                }}
            </style>
        </head>
        <body>
            <h1>Generate Invitation Link</h1>
            <div class="form-group">
                <label for="invitee">Invitee Name:</label>
                <input type="text" id="invitee" name="invitee" required>
            </div>
            <button onclick="submitForm()">Generate Invitation</button>
            <div id="result"></div>
            <div id="error" class="error"></div>

            <script>
                async function submitForm() {{
                    const invitee = document.getElementById('invitee').value;
                    const resultDiv = document.getElementById('result');
                    const errorDiv = document.getElementById('error');
                    
                    if (!invitee) {{
                        errorDiv.textContent = 'Please enter an invitee name';
                        return;
                    }}

                    try {{
                        const response = await fetch(window.location.href, {{
                            method: 'POST',
                            headers: {{
                                'Content-Type': 'application/json',
                                'X-authentik-username': document.querySelector('meta[name="authentik-username"]').content
                            }},
                            body: JSON.stringify({{
                                'invitee-name': invitee
                            }})
                        }});

                        const data = await response.json();
                        
                        if (response.ok) {{
                            resultDiv.style.display = 'block';
                            resultDiv.innerHTML = data.message;
                            errorDiv.textContent = '';
                        }} else {{
                            errorDiv.textContent = data.error || 'An error occurred';
                            resultDiv.style.display = 'none';
                        }}
                    }} catch (error) {{
                        errorDiv.textContent = 'Failed to submit form: ' + error;
                        resultDiv.style.display = 'none';
                    }}
                }}
            </script>
        </body>
        </html>
        """
        return Response(text=html, content_type='text/html')

    @web.post("/generate")
    async def web_generate(self, req: Request) -> Response:
        if not self.config.get("serve_web", False):
            return Response(text="Web interface is disabled", status=403)
            
        try:
            data = await req.json()
            invitee = data.get("invitee-name")
            sender = req.headers.get("X-authentik-username")

            if not invitee:
                return json_response({"error": "invitee-name is required"}, status=400)
            if not sender:
                return json_response({"error": "SSO authentication is required to use this endpoint"}, status=400)

            # Create a mock MessageEvent-like object
            class MockEvent:
                def __init__(self, sender):
                    self.sender = sender
                    self.room_id = None

                async def mark_read(self):
                    pass

                async def reply(self, msg, allow_html=True):
                    return msg

            mock_evt = MockEvent(sender)

            if not await self.can_manage(mock_evt):
                return json_response({"error": "User not authorized"}, status=403)

            self.set_api_endpoints()
            invitee = self.sanitize(invitee)

            ex_date = datetime.datetime.strftime(
                (datetime.datetime.now() + datetime.timedelta(days=self.config["expiration"])),
                "%Y-%m-%dT%H:%M")
            
            headers = {
                'Authorization': f"Bearer {self.config['admin_token']}",
                'Content-Type': 'application/json'
            }
            
            try:
                flow_id = self.config["flow_id"]
                response = await self.http.post(
                    f"{self.config['api_url']}", 
                    headers=headers,
                    json={
                        "name": invitee,
                        "fixed_data": {"attributes.notes": f"invited by {sender}"},
                        "expires": ex_date,
                        "single_use": True,
                        "flow": flow_id
                    }
                )
                status = response.status
                resp_json = await response.json()
            except Exception as e:
                return json_response({
                    "error": f"Failed to create invitation: {str(e)}"
                }, status=500)

            try:
                token = resp_json['pk']
                slug = resp_json['flow_obj']['slug']
            except Exception as e:
                return json_response({
                    "error": f"Invalid response from Authentik: {str(e)}"
                }, status=500)

            if self.config['message']:
                msg = self.config["message"].format(
                    token=token,
                    ak_url=self.config['ak_url'],
                    slug=slug,
                    expiration=self.config['expiration']
                )
            else:
                msg = '\n'.join([
                    "Invitation link created!",
                    "",
                    "Your unique url for registering is:",
                    f"{self.config['ak_url']}/if/flow/{slug}/?itoken={token}",
                    f"This invite will expire in {self.config['expiration']} days.",
                    "If it expires before use, you must request a new invitation."
                ])

            return json_response({
                "message": msg,
                "token": token,
                "url": f"{self.config['ak_url']}/if/flow/{slug}/?itoken={token}"
            })

        except Exception as e:
            return json_response({
                "error": f"Internal server error: {str(e)}"
            }, status=500)

    @sso.subcommand("list", help="List all invites that have been generated.")
    async def list(self, evt: MessageEvent) -> None:
        await evt.mark_read()

        if not await self.can_manage(evt):
            return

        try:
            status, resp_json = await self.ak_request("GET", "stages/invitation/invitations/")
            invites = [i["name"] for i in resp_json['results']]
        except Exception as e:
            self.log.exception(e)
            await evt.respond(f"request failed: {e}")
            return None
        
        # this isn't formatted nicely but i don't really care that much
        await evt.respond(f"<pre><code format=json>{invites}</code></pre>", allow_html=True)

    @sso.subcommand("group", help="Manage Authentik group membership.")
    async def group(self, evt: MessageEvent) -> None:
        pass

    async def _check_group_command(self, evt: MessageEvent, group: str) -> Optional[str]:
        """Shared permission/allowlist checks. Returns the canonical group name or None."""
        await evt.mark_read()
        if not await self.can_manage_groups(evt):
            return None
        group = group.strip().strip('"\'').strip()
        if not group:
            await evt.reply("please tell me which group")
            return None
        canonical = self.resolve_manageable_group(group)
        if canonical is None:
            await evt.reply(f"`{group}` is not in the list of groups I'm allowed to manage.")
            return None
        return canonical

    async def _change_membership(self, evt: MessageEvent, user: str, group: str, action: str) -> None:
        group_name = await self._check_group_command(evt, group)
        if group_name is None:
            return
        try:
            username = self.to_ak_username(user)
        except ValueError as e:
            await evt.reply(str(e))
            return
        if not username:
            await evt.reply("please tell me which user")
            return
        try:
            ak_group = await self.lookup_group(group_name)
            if action == "add_user" and await self.is_privileged_group(ak_group):
                self.log.warning(f"{evt.sender} tried to add {username} to superuser group {group_name}")
                await evt.reply(f"`{group_name}` (or a parent group) grants superuser; refusing.")
                return
            ak_user = await self.lookup_user(username)
            status, body = await self.ak_request(
                "POST", f"core/groups/{ak_group['pk']}/{action}/", json={"pk": ak_user["pk"]})
        except LookupError as e:
            await evt.reply(str(e))
            return
        except Exception as e:
            self.log.exception(e)
            await evt.reply(f"request to Authentik failed: {e}")
            return

        if status not in (200, 204):
            self.log.error(f"{action} {username} -> {group_name} failed: HTTP {status} {body}")
            await evt.reply(f"Authentik refused that (HTTP {status}): {body}")
            return

        verb = "added" if action == "add_user" else "removed"
        prep = "to" if action == "add_user" else "from"
        self.log.info(f"{evt.sender} {verb} {username} {prep} group {group_name}")
        await evt.reply(f"{verb} `{username}` {prep} `{group_name}`")

    @group.subcommand("add", help="Add a user to a group: group add <user> <group>")
    @command.argument("user", "username or Matrix ID", required=True)
    @command.argument("group", "group name", pass_raw=True, required=True)
    async def group_add(self, evt: MessageEvent, user: str, group: str) -> None:
        await self._change_membership(evt, user, group, "add_user")

    @group.subcommand("remove", help="Remove a user from a group: group remove <user> <group>")
    @command.argument("user", "username or Matrix ID", required=True)
    @command.argument("group", "group name", pass_raw=True, required=True)
    async def group_remove(self, evt: MessageEvent, user: str, group: str) -> None:
        await self._change_membership(evt, user, group, "remove_user")

    @group.subcommand("list", help="List manageable groups, or members of a group: group list [group]")
    @command.argument("group", "group name", pass_raw=True, required=False)
    async def group_list(self, evt: MessageEvent, group: str) -> None:
        if not (group or "").strip().strip('"\'').strip():
            await evt.mark_read()
            if not await self.can_manage_groups(evt):
                return
            groups = self.config["manageable_groups"] or []
            if not groups:
                await evt.reply("No groups are configured as manageable (`manageable_groups` is empty).")
                return
            await evt.reply("Groups I can manage:\n" + "\n".join(f"- {g}" for g in groups))
            return
        group_name = await self._check_group_command(evt, group)
        if group_name is None:
            return
        try:
            ak_group = await self.lookup_group(group_name)
            members = []
            page = 1
            while True:
                status, body = await self.ak_request("GET", "core/users/", params={
                    "groups_by_pk": ak_group["pk"], "page": page, "page_size": 100})
                if status != 200 or not isinstance(body, dict):
                    raise LookupError(f"member lookup failed (HTTP {status})")
                members += [u["username"] for u in body.get("results", [])]
                if not body.get("pagination", {}).get("next"):
                    break
                page += 1
        except LookupError as e:
            await evt.reply(str(e))
            return
        except Exception as e:
            self.log.exception(e)
            await evt.reply(f"request to Authentik failed: {e}")
            return

        if not members:
            await evt.reply(f"`{group_name}` has no members.")
            return
        await evt.reply(f"**{group_name}** ({len(members)}):\n" + "\n".join(f"- {m}" for m in sorted(members)))
