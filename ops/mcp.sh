#!/usr/bin/env bash
# mcp.sh — call an api-studio (production) MCP tool and print the tool's JSON result.
#   ./ops/mcp.sh <tool_name> '<arguments-json>'
#   ./ops/mcp.sh quote_overview__getQuoteOverview '{"sym":"RELIANCE"}'
set -uo pipefail
URL="${API_STUDIO_MCP:-https://beta-api-studio-api.example.invalid/mcp/}"
H=(-H "Content-Type: application/json" -H "Accept: application/json, text/event-stream")

tool="${1:?tool name}"; args="${2:-{}}"

SID=$(curl -s -D - --max-time 15 "${H[@]}" -X POST "$URL" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"arya-xverify","version":"1"}}}' 2>/dev/null \
  | grep -i "mcp-session-id" | awk '{print $2}' | tr -d '\r')
curl -s --max-time 10 "${H[@]}" -H "mcp-session-id: $SID" -X POST "$URL" \
  -d '{"jsonrpc":"2.0","method":"notifications/initialized"}' >/dev/null 2>&1

curl -s --max-time 30 "${H[@]}" -H "mcp-session-id: $SID" -X POST "$URL" \
  -d "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/call\",\"params\":{\"name\":\"$tool\",\"arguments\":$args}}" 2>/dev/null \
  | sed 's/^data: //' | python3 -c "
import sys,json
for line in sys.stdin:
    line=line.strip()
    if not line.startswith('{'): continue
    d=json.loads(line)
    r=d.get('result')
    if r is None:
        print(json.dumps(d)); continue
    # MCP tool results are usually result.content[].text (often JSON-encoded)
    for c in r.get('content',[]):
        t=c.get('text','')
        try: print(json.dumps(json.loads(t), indent=1))
        except Exception: print(t)
"
