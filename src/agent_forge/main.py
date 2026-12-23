import os
import re
from fastapi import FastAPI, Request, Response
from slack_bolt import App
from slack_bolt.adapter.fastapi import SlackRequestHandler

from .mcp_server import router as mcp_router
from .agent import Agent

# Initialize FastAPI App
app = FastAPI(title="AgentForge Triage Server", version="0.1.0")
app.include_router(mcp_router, prefix="/mcp")

@app.get("/")
async def health():
    return {"status": "ok"}

@app.post("/slack/events")
async def slack_events(request: Request):
    """Route Slack event payloads to the Bolt app handler."""
    if app_handler is None:
        return Response(status_code=503)
    return await app_handler.handle(request)

# Slack Command & Event Handlers
def handle_triage_command(ack, body, client, say):
    """
    Handle slash commands like /triage payments 500s on checkout.
    Acknowledge first, then process asynchronously to avoid 3s timeout.
    """
    ack()
    channel_id = body.get("channel_id")
    text = body.get("text", "").strip()

    if not text:
        say("Please provide a service and symptoms, e.g. `/triage payments 500s on checkout`")
        return

    import asyncio

    async def process_triage():
        say(f"🔍 *AgentForge* starting incident triage for: `{text}`...")
        agent = Agent()
        try:
            res = await agent.run(text)
            summary = res.get("summary", "No diagnosis returned.")
            client.chat_postMessage(
                channel=channel_id,
                text=f"📋 *Incident Triage Report*\n\n{summary}"
            )
        except Exception as e:
            client.chat_postMessage(
                channel=channel_id,
                text=f"❌ Triage failed: {e}"
            )

    loop = asyncio.get_event_loop()
    if loop.is_running():
        loop.create_task(process_triage())
    else:
        asyncio.run(process_triage())


def handle_app_mentions(event, client, say):
    """
    Handle direct mentions of @AgentForge in channel threads.
    """
    text = event.get("text", "")
    channel_id = event.get("channel")
    thread_ts = event.get("thread_ts") or event.get("ts")

    # Clean the mention syntax
    clean_text = re.sub(r"<@\w+>", "", text).strip()

    if not clean_text:
        say(text="Please describe the issue you want to investigate.", thread_ts=thread_ts)
        return

    import asyncio

    async def process_mention():
        say(text=f"🔍 *AgentForge* investigating thread query: `{clean_text}`...", thread_ts=thread_ts)
        agent = Agent()
        try:
            res = await agent.run(clean_text)
            summary = res.get("summary", "No diagnosis returned.")
            client.chat_postMessage(
                channel=channel_id,
                thread_ts=thread_ts,
                text=f"📋 *Investigation Result*:\n\n{summary}"
            )
        except Exception as e:
            client.chat_postMessage(
                channel=channel_id,
                thread_ts=thread_ts,
                text=f"❌ Investigation failed: {e}"
            )

    loop = asyncio.get_event_loop()
    if loop.is_running():
        loop.create_task(process_mention())
    else:
        asyncio.run(process_mention())


def build_slack_handler():
    token = os.getenv("SLACK_BOT_TOKEN")
    secret = os.getenv("SLACK_SIGNING_SECRET")
    if not token or not secret:
        return None
    bolt = App(token=token, signing_secret=secret, token_verification_enabled=False,
               request_verification_enabled=True)
    bolt.command("/triage")(handle_triage_command)
    bolt.event("app_mention")(handle_app_mentions)
    return SlackRequestHandler(bolt)


app_handler = build_slack_handler()
