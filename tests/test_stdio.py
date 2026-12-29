import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def test_stdio_discovery_and_missing_credentials(tmp_path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-m", "tg_mcp", "serve"],
        cwd=str(tmp_path),
        env={"LOCALAPPDATA": str(tmp_path)},
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()
        tools = (await client.list_tools()).tools
        assert {t.name for t in tools} == {
            "get_post",
            "find_chats",
            "read_messages",
            "read_comments",
            "find_topics",
            "download_media",
        }
        assert all(t.outputSchema and t.annotations.destructiveHint is False for t in tools)
        result = await client.call_tool("get_post", {"ref": "t.me/example/10"})
        assert result.isError and "Login required" in result.content[0].text
        invalid = await client.call_tool("read_messages", {"chat": "@example", "limit": 51})
        assert invalid.isError and "Login required" not in invalid.content[0].text
