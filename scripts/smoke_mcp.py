"""Exercise the installed MCP SDK over a real stdio subprocess, without API calls."""
import asyncio
import json
import os
import sys
from pathlib import Path
from mcp import Client
from mcp.client.stdio import StdioServerParameters


async def main():
    root=Path(__file__).resolve().parents[1]
    env={k:v for k,v in os.environ.items() if k not in {"ANTHROPIC_API_KEY","GEMINI_API_KEY","GOOGLE_API_KEY"}}
    params=StdioServerParameters(command=sys.executable,args=["-m","bidlevel.server"],cwd=str(root),env=env)
    async with Client(params) as client:
        listing=await client.list_tools()
        names={t.name for t in listing.tools}
        assert {"sample_comparison","analyze_package","extract_bid","extract_scope","level_bids","draft_clarifications"}<=names
        result=await client.call_tool("sample_comparison",{"priced_warranty":True})
        assert not result.is_error,result.content
        data=result.structured_content
        assert data["decision"]["status"]=="provisional",data
        payload={"scope":data["scope"],"bids":data["bids"],"matches":data["matches"],"comparison_inputs":data["inputs"]}
        leveled=await client.call_tool("level_bids",payload)
        assert not leveled.is_error,leveled.content
        assert leveled.structured_content["totals"][0]["known_subtotal"]=="9500000"
        unpriced=await client.call_tool("sample_comparison",{"priced_warranty":False})
        assert unpriced.structured_content["decision"]["status"]=="withheld"
        questions=await client.call_tool("draft_clarifications",{"report":data})
        assert not questions.is_error,questions.content
        tampered=json.loads(json.dumps(payload))
        tampered["bids"][0]["facts"][1]["source"]["verified"]=True
        rejected=await client.call_tool("level_bids",tampered)
        assert rejected.is_error,"Client-supplied trust field must be rejected"
        print(json.dumps({"transport":"stdio subprocess","tools":sorted(names),"priced":"provisional","unpriced":"withheld",
                          "structured_leveling":"passed","clarifications":"passed","forged_verification":"rejected"},indent=2))


if __name__=="__main__":asyncio.run(main())
