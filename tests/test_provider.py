"""Real SDK response/config types, mocked transport: no keys or paid requests."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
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
    assert options.timeout==120000 and options.retry_options.attempts==1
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
    assert config.response_mime_type=="application/json" and config.max_output_tokens==12000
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


def test_thinking_tokens_are_included_in_user_price_estimate(transport,monkeypatch):
    monkeypatch.setenv("GEMINI_INPUT_PRICE","1")
    monkeypatch.setenv("GEMINI_OUTPUT_PRICE","2")
    transport[0].models.generate_content.return_value=response()
    provider=GeminiProvider(api_key="unit-test-key")
    provider.ask(ScopeDraft,"input")
    assert Decimal(provider.stats["cost_usd"])==Decimal("0.00015")


def test_gemini_pipeline_with_real_pdfs_and_mocked_responses(transport,tmp_path):
    store=Store(tmp_path)
    fixture=demo(store)
    scope_draft={"requirements":[dict(description=s.description,category=s.category,comparator=s.comparator,
                                     expected=str(s.expected) if s.expected is not None else None,unit=s.unit,
                                     must_have=s.must_have,trigger=s.trigger,page_index=s.source.page_index,quote=s.source.quote)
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
    assert len(list((store.root/"runs").glob("partial-*.json")))==2


def test_explicit_claude_factory_still_works(transport,monkeypatch):
    import anthropic
    client=SimpleNamespace(close=Mock())
    monkeypatch.setattr(anthropic,"Anthropic",Mock(return_value=client))
    with create_provider("claude",api_key="unit-test-claude-key") as provider:
        assert isinstance(provider,ClaudeProvider)
        assert provider.stats["provider"]=="claude"
    client.close.assert_called_once()
