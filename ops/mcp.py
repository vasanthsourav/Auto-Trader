#!/usr/bin/env python3
"""Call an api-studio (production) MCP tool and print the tool's JSON result.

  ./ops/mcp.py <tool_name> '<arguments-json>'
  ./ops/mcp.py quote_overview__getQuoteOverview '{"sym":"RELIANCE"}'
  ./ops/mcp.py list            # list available tools
"""
import sys, json, os, urllib.request

URL = os.environ.get("API_STUDIO_MCP", "https://beta-api-studio-api.example.invalid/mcp/")


def post(body, sid=None):
    headers = {"Content-Type": "application/json",
               "Accept": "application/json, text/event-stream"}
    if sid:
        headers["mcp-session-id"] = sid
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers=headers, method="POST")
    resp = urllib.request.urlopen(req, timeout=40)
    out = None
    for line in resp.read().decode().splitlines():
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if line.startswith("{"):
            out = json.loads(line)
    return out, resp.headers.get("mcp-session-id")


def session():
    _, sid = post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                              "clientInfo": {"name": "arya-xverify", "version": "1"}}})
    post({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
    return sid


def call(tool, args, sid=None):
    sid = sid or session()
    res, _ = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                   "params": {"name": tool, "arguments": args}}, sid)
    r = (res or {}).get("result")
    if r is None:
        return res
    texts = []
    for c in r.get("content", []):
        t = c.get("text", "")
        try:
            texts.append(json.loads(t))
        except Exception:
            texts.append(t)
    return texts[0] if len(texts) == 1 else texts


def main():
    if len(sys.argv) < 2 or sys.argv[1] == "list":
        sid = session()
        res, _ = post({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, sid)
        for t in res["result"]["tools"]:
            print(t["name"])
        return
    tool = sys.argv[1]
    args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    print(json.dumps(call(tool, args), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
