"""Real SDK response/config types, mocked transport: no keys or paid requests."""
import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import httpx2 as httpx
from google import genai
from google.genai import types, errors

from bidlevel.ingest import Store
from bidlevel.pipeline import demo, analyze_registered
from bidlevel.provider import (GeminiProvider, ClaudeProvider, ScopeDraft, BidDraft, MatchDraft,
                               create_provider, default_model)


@pytest.fixture
def transport(monkeypatch):
    for name in ["BIDLEVEL_PROVIDER","BIDLEVEL_MODEL","GEMINI_MODEL","CLAUDE_MODEL","GEMINI_API_KEY","GOOGLE_API_KEY",
                 "ANTHROPIC_API_KEY","GEMINI_INPUT_PRICE","GEMINI_OUTPUT_PRICE"]:
        monkeypatch.delenv(name,raising=False)
    client=SimpleNamespace(models=SimpleNamespace(generate_content=Mock()),close=Mock())
    constructor=Mock(return_value=client)
    monkeypatch.setattr(genai,"Client",constructor)
    return client,constructor


def response(text='{"requirements":[]}',finish="STOP"):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(finish_reason=finish,content=types.Content(parts=[types.Part(text=text)]))],
        usage_metadata=types.GenerateContentResponseUsageMetadata(prompt_token_count=100,candidates_token_count=20,
                                                                 thoughts_token_count=5,cached_content_token_count=10),
        model_version="gemini-tested-response-version")


def test_factory_defaults_to_gemini_and_validates_key(transport,monkeypatch):
    with pytest.raises(ValueError,match="GEMINI_API_KEY"):
        create_provider()
    monkeypatch.setenv("GEMINI_API_KEY","unit-test-key")
    provider=create_provider()
    assert isinstance(provider,GeminiProvider)
    assert provider.model=="gemini-4-hydrogen"
    client,constructor=transport
    options=constructor.call_args.kwargs["http_options"]
    assert options.timeout==120000 and options.retry_options.attempts==3
    assert options.retry_options.http_status_codes==[502,503,504]
    with provider:
        pass
    client.close.assert_called_once()


def test_model_configuration_is_separate_for_each_provider(transport,monkeypatch):
    monkeypatch.setenv("BIDLEVEL_MODEL","claude-legacy-model")
    assert default_model("gemini")=="gemini-4-hydrogen"
    assert default_model("claude")=="claude-legacy-model"
    monkeypatch.setenv("GEMINI_MODEL","gemini-user-selected")
    assert default_model("gemini")=="gemini-user-selected"
    with pytest.raises(ValueError,match="fallback"):
        create_provider("unknown",api_key="unit-test-key")


def test_gemini_structured_response_and_usage(transport):
    client,_=transport
    client.models.generate_content.return_value=response()
    provider=GeminiProvider(api_key="unit-test-key")
    result=provider.ask(ScopeDraft,"untrusted input")
    assert result.requirements==[]
    config=client.models.generate_content.call_args.kwargs["config"]
    assert config.response_json_schema==ScopeDraft.model_json_schema()
    assert config.response_mime_type=="application/json" and config.max_output_tokens==32768
    assert provider.stats["input_tokens"]==100
    assert provider.stats["output_tokens"]==20
    assert provider.stats["thinking_tokens"]==5
    assert provider.stats["cached_input_tokens"]==10
    assert provider.stats["response_model_version"]=="gemini-tested-response-version"
    assert provider.stats["provider"]=="gemini" and provider.stats["calls"]==1
    assert provider.stats["cost_usd"] is None  # Billing tier is not guessed from model name.
    assert "unit-test-key" not in str(provider.stats)


@pytest.mark.parametrize("finish,text",[("MAX_TOKENS",'{"requirements":[]}'),("SAFETY","blocked")])
def test_incomplete_or_blocked_output_is_rejected(transport,finish,text):
    transport[0].models.generate_content.return_value=response(text,finish)
    with pytest.raises(ValueError,match="blocked or truncated"):
        GeminiProvider(api_key="unit-test-key").ask(ScopeDraft,"input")


def test_invalid_structured_json_is_not_used_or_echoed(transport):
    transport[0].models.generate_content.return_value=response('{"private_document_text":"do not echo"}')
    with pytest.raises(ValueError,match="required extraction schema") as caught:
        GeminiProvider(api_key="unit-test-key").ask(ScopeDraft,"input")
    assert "private_document_text" not in str(caught.value)


@pytest.mark.parametrize("field,value",[
    ("kind","Delta Integrated Switchboards"),("scope_status","not_mentioned"),
])
def test_invalid_fact_tags_are_rejected_at_extraction_boundary(transport,field,value):
    import json
    fact=dict(page_index=1,quote="Delta Integrated Switchboards",attribute="Supplier",kind="vendor",
              scope_status="included",value_text="Delta Integrated Switchboards",unit="",trigger="")
    fact[field]=value
    transport[0].models.generate_content.return_value=response(json.dumps({"facts":[fact],"commercial_issues":[]}))
    provider=GeminiProvider(api_key="unit-test-key")
    with pytest.raises(ValueError,match="required extraction schema") as caught:
        provider.ask(BidDraft,"input")
    assert "Delta Integrated Switchboards" not in str(caught.value)
    sent=transport[0].models.generate_content.call_args.kwargs["config"].response_json_schema
    assert set(sent["$defs"]["FactDraft"]["properties"]["kind"]["enum"])=={"vendor","price","service","numeric","text","date"}


@pytest.mark.parametrize("field,value",[
    ("category","ratings"),("comparator","greater than"),("expected","five years"),
])
def test_invalid_requirement_fields_fail_before_domain_conversion(transport,field,value):
    import json
    requirement=dict(page_index=1,quote="Warranty must be 5 years.",description="Warranty",category="commercial",
                     comparator="gte",expected="5",unit="years",must_have=True,trigger="SAT")
    requirement[field]=value
    transport[0].models.generate_content.return_value=response(json.dumps({"requirements":[requirement]}))
    with pytest.raises(ValueError,match="required extraction schema"):
        GeminiProvider(api_key="unit-test-key").ask(ScopeDraft,"input")


def test_vendor_name_is_accepted_in_value_not_kind(transport,tmp_path):
    import json
    fixture=demo(Store(tmp_path))
    doc=fixture.documents[0]
    fact=dict(page_index=1,quote="Delta Integrated Switchboards",attribute="Supplier",kind="vendor",
              scope_status="included",value_text="Delta Integrated Switchboards",unit="",trigger="")
    transport[0].models.generate_content.return_value=response(json.dumps({"facts":[fact],"commercial_issues":[]}))
    bid=GeminiProvider(api_key="unit-test-key").extract_bid(doc,"delta")
    assert bid.facts[0].kind=="vendor"
    assert bid.facts[0].value_text=="Delta Integrated Switchboards"


def test_invalid_fact_response_regenerates_once_without_guessing(transport):
    import json
    fact=dict(page_index=1,quote="Delta Integrated Switchboards",attribute="Supplier",kind="vendor",
              scope_status="included",value_text="Delta Integrated Switchboards",unit="",trigger="")
    bad=dict(fact,kind="Delta Integrated Switchboards")
    client,_=transport
    client.models.generate_content.side_effect=[
        response(json.dumps({"facts":[bad],"commercial_issues":[]})),
        response(json.dumps({"facts":[fact],"commercial_issues":[]})),
    ]
    provider=GeminiProvider(api_key="unit-test-key")
    result=provider.ask(BidDraft,"Original evidence")
    assert result.facts[0].kind=="vendor"
    assert provider.stats["calls"]==2 and provider.stats["schema_regenerations"]==1
    assert client.models.generate_content.call_count==2
    assert all(call.kwargs['model']==provider.model for call in client.models.generate_content.call_args_list)
    assert "Original evidence" in client.models.generate_content.call_args.kwargs['contents']


def test_invalid_fields_stop_after_one_regeneration(transport):
    client,_=transport
    client.models.generate_content.return_value=response('{"unexpected":"private input"}')
    provider=GeminiProvider(api_key="unit-test-key")
    with pytest.raises(ValueError,match="after one regeneration") as caught:
        provider.ask(ScopeDraft,"input")
    assert client.models.generate_content.call_count==2
    assert "private input" not in str(caught.value)


@pytest.mark.parametrize("code,message",[(429,"quota/rate limit"),(403,"access was denied"),(404,"model not found"),(500,"request failed")])
def test_provider_errors_are_safe_and_never_fall_back(transport,code,message):
    client,_=transport
    client.models.generate_content.side_effect=errors.ClientError(code,{"error":{"message":"unit-test-key and private input"}})
    provider=GeminiProvider(api_key="unit-test-key")
    with pytest.raises(ValueError,match=message) as caught:
        provider.ask(ScopeDraft,"input")
    assert "unit-test-key" not in str(caught.value)
    client.models.generate_content.assert_called_once()
    assert provider.stats["calls"]==1


@pytest.mark.parametrize("failure,message",[
    (httpx.ConnectError("secret-key private request"),"Could not connect securely"),
    (httpx.ConnectTimeout("secret-key private request"),"timed out"),
    (httpx.ReadTimeout("secret-key private request"),"timed out"),
    (httpx.ProxyError("secret-key private request"),"Could not connect securely"),
])
def test_transport_errors_are_actionable_and_sanitized(transport,failure,message):
    client,_=transport
    client.models.generate_content.side_effect=failure
    with pytest.raises(ValueError,match=message) as caught:
        GeminiProvider(api_key="unit-test-key").ask(ScopeDraft,"private input")
    assert "secret-key" not in str(caught.value)
    assert "private request" not in str(caught.value)
    client.models.generate_content.assert_called_once()


@pytest.mark.parametrize("statuses,expected_calls",[
    ([503,503,200],3),([503,503,503],3),([429],1),([403],1),
])
def test_sdk_retries_only_temporary_server_errors(monkeypatch,statuses,expected_calls):
    """Exercise the real SDK retry transport without a network or model call."""
    real_client=genai.Client
    requests=[]
    def handle(request):
        requests.append(request)
        code=statuses[len(requests)-1]
        body=(response().model_dump(mode="json",by_alias=True,exclude_none=True) if code==200
              else {"error":{"code":code,"message":"private upstream error","status":"UNAVAILABLE"}})
        return httpx.Response(code,json=body)
    def client_with_mock_transport(**kwargs):
        options=kwargs["http_options"]
        options.client_args={"transport":httpx.MockTransport(handle)}
        options.retry_options.initial_delay=0.001
        options.retry_options.max_delay=0.002
        return real_client(**kwargs)
    monkeypatch.setattr(genai,"Client",client_with_mock_transport)
    with GeminiProvider(api_key="unit-test-key",model="gemini-test") as provider:
        if statuses[-1]==200:
            assert provider.ask(ScopeDraft,"test").requirements==[]
        else:
            with pytest.raises(ValueError) as caught:provider.ask(ScopeDraft,"test")
            assert "private upstream error" not in str(caught.value)
            if statuses[0]==503:assert "after 3 attempts" in str(caught.value)
    assert len(requests)==expected_calls
    assert len({str(r.url) for r in requests})==1


def test_thinking_tokens_are_included_in_user_price_estimate(transport,monkeypatch):
    monkeypatch.setenv("GEMINI_INPUT_PRICE","1")
    monkeypatch.setenv("GEMINI_OUTPUT_PRICE","2")
    transport[0].models.generate_content.return_value=response()
    provider=GeminiProvider(api_key="unit-test-key")
    provider.ask(ScopeDraft,"input")
    assert Decimal(provider.stats["cost_usd"])==Decimal("0.00015")


def package_replies(fixture):
    """Mocked model replies for scope, then extract+match for the first two fixture bids."""
    scope_draft={"requirements":[dict(description=s.description,category=s.category,comparator=s.comparator,
                                     expected=str(s.expected) if s.expected is not None else None,unit=s.unit,
                                     must_have=s.must_have,trigger=s.trigger,cost_bearing=s.cost_bearing,
                                     page_index=s.source.page_index,quote=s.source.quote)
                                 for s in fixture.scope]}
    replies=[response(ScopeDraft.model_validate(scope_draft).model_dump_json())]
    for i,bid in enumerate(fixture.bids[:2],1):
        draft={"facts":[dict(attribute=f.attribute,kind=f.kind,scope_status=f.scope_status,value_text=f.value_text,
                             unit=f.unit,trigger=f.trigger,page_index=f.source.page_index,quote=f.source.quote) for f in bid.facts],
               "commercial_issues":bid.commercial_issues}
        match=fixture.matches[i-1].model_copy(deep=True)
        ids={f.id:f"bid-{i}-F{j:03d}" for j,f in enumerate(bid.facts,1)}
        for m in match.matches:m.fact_ids=[ids[f] for f in m.fact_ids]
        replies.extend([response(BidDraft.model_validate(draft).model_dump_json()),
                        response(MatchDraft(matches=match.matches).model_dump_json())])
    inputs=fixture.inputs.model_copy(deep=True)
    for a in inputs.adjustments:a.bid_id={"voltedge":"bid-1","shaktiman":"bid-2"}[a.bid_id]
    return replies,inputs


def test_failed_run_resumes_completed_stages_without_new_calls(transport,tmp_path):
    store=Store(tmp_path)
    fixture=demo(store)
    replies,inputs=package_replies(fixture)
    spec,bids=fixture.scope[0].source.document_id,[b.document_id for b in fixture.bids[:2]]
    # Bid 2's extraction fails with a persistent server error after scope and bid 1 completed.
    error=errors.ServerError(503,{"error":{"message":"unavailable","status":"UNAVAILABLE"}})
    transport[0].models.generate_content.side_effect=[*replies[:3],error,error,error]
    with GeminiProvider(api_key="unit-test-key") as provider:
        with pytest.raises(Exception):
            analyze_registered(spec,bids,inputs,provider,store)
    failed=[json.loads(p.read_text(encoding="utf-8")) for p in (store.root/"runs").glob("manifest-*.json")]
    assert len(failed)==1 and failed[0]["status"]=="failed"
    assert {s["name"]:s["status"] for s in failed[0]["stages"]}=={"scope":"done","bid-1":"done","bid-2":"running"}
    # Retry: only bid 2 calls the model; scope and bid 1 are resumed from the stage cache.
    transport[0].models.generate_content.side_effect=replies[3:]
    with GeminiProvider(api_key="unit-test-key") as provider:
        report=analyze_registered(spec,bids,inputs,provider,store)
    assert report.run_stats["calls"]==2 and report.run_stats["resumed_stages"]==["scope","bid-1"]
    assert report.decision.candidate_bid_id=="bid-2"
    manifests=[json.loads(p.read_text(encoding="utf-8")) for p in (store.root/"runs").glob("manifest-*.json")]
    assert sorted(m["status"] for m in manifests)==["completed","failed"]  # unique run identities, nothing overwritten
    # A different model is a different configuration: nothing is reused.
    transport[0].models.generate_content.side_effect=replies
    with GeminiProvider(api_key="unit-test-key",model="gemini-other-model") as provider:
        fresh=analyze_registered(spec,bids,inputs,provider,store)
    assert fresh.run_stats["resumed_stages"]==[] and fresh.run_stats["calls"]==5


def test_gemini_pipeline_with_real_pdfs_and_mocked_responses(transport,tmp_path):
    store=Store(tmp_path)
    fixture=demo(store)
    scope_draft={"requirements":[dict(description=s.description,category=s.category,comparator=s.comparator,
                                     expected=str(s.expected) if s.expected is not None else None,unit=s.unit,
                                     must_have=s.must_have,trigger=s.trigger,cost_bearing=s.cost_bearing,
                                     page_index=s.source.page_index,quote=s.source.quote)
                                 for s in fixture.scope]}
    replies=[response(ScopeDraft.model_validate(scope_draft).model_dump_json())]
    for i,bid in enumerate(fixture.bids[:2],1):
        draft={"facts":[dict(attribute=f.attribute,kind=f.kind,scope_status=f.scope_status,value_text=f.value_text,
                             unit=f.unit,trigger=f.trigger,page_index=f.source.page_index,quote=f.source.quote) for f in bid.facts],
               "commercial_issues":bid.commercial_issues}
        match=fixture.matches[i-1].model_copy(deep=True)
        ids={f.id:f"bid-{i}-F{j:03d}" for j,f in enumerate(bid.facts,1)}
        for m in match.matches:m.fact_ids=[ids[f] for f in m.fact_ids]
        replies.extend([response(BidDraft.model_validate(draft).model_dump_json()),
                        response(MatchDraft(matches=match.matches).model_dump_json())])
    transport[0].models.generate_content.side_effect=replies
    inputs=fixture.inputs.model_copy(deep=True)
    for a in inputs.adjustments:a.bid_id={"voltedge":"bid-1","shaktiman":"bid-2"}[a.bid_id]
    with GeminiProvider(api_key="unit-test-key") as provider:
        report=analyze_registered(fixture.scope[0].source.document_id,[b.document_id for b in fixture.bids[:2]],inputs,provider,store)
    assert report.mode=="live"  # Pipeline path tested; transport is mocked, not a live quality claim.
    assert report.decision.status=="provisional" and report.decision.candidate_bid_id=="bid-2"
    assert [t.known_subtotal for t in report.totals]==[Decimal("9500000"),Decimal("9200000")]
    assert report.run_stats["provider"]=="gemini" and report.run_stats["calls"]==5
    assert "unit-test-key" not in report.model_dump_json()
    assert len(list((store.root/"stages").glob("*.json")))==3  # scope + one stage per bid, keyed by content
    manifest=json.loads((store.root/"runs"/f"manifest-{report.run_stats['run_manifest']}.json").read_text(encoding="utf-8"))
    assert manifest["status"]=="completed" and [s["status"] for s in manifest["stages"]]==["done","done","done"]


def test_explicit_claude_factory_still_works(transport,monkeypatch):
    import anthropic
    client=SimpleNamespace(close=Mock())
    monkeypatch.setattr(anthropic,"Anthropic",Mock(return_value=client))
    with create_provider("claude",api_key="unit-test-claude-key") as provider:
        assert isinstance(provider,ClaudeProvider)
        assert provider.stats["provider"]=="claude"
    client.close.assert_called_once()
