"""Judge providers. Each returns (state, response_or_None, message).

state: evaluated | awaiting_judgement | judge_error
To add a provider, subclass Judge and register it in PROVIDERS.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile

from ..core import config, fsutil, schemas
from . import packet


class Judge:
    provisional = False
    prior = None  # prior_runs.Earlier, when judgements of unchanged work are copied from earlier runs

    def __init__(self, run, rules):
        self.run, self.rules = run, rules

    def paths(self, data):
        unit = fsutil.slug(data["unit_code"])
        base = self.run / "judge"
        return (base / "requests" / unit / f"{data['learner_id']}.request.md",
                base / "responses" / unit / f"{data['learner_id']}.response.json")

    def cached(self, data):
        """A stored response, only if it answers exactly this request."""
        _, path = self.paths(data)
        if not fsutil.exists(path):
            return None, ""
        try:
            response = fsutil.read_json(path)
            schemas.validate(response, "judge_response", path.name)
        except (ValueError, UnicodeDecodeError) as exc:
            return None, f"existing response is invalid: {exc}"
        for key in ("request_hash", "learner_id", "unit_code"):
            if response[key] != data[key]:
                return None, (f"existing response is stale ({key} differs: evidence, criteria or "
                              "rules changed since it was written)")
        return response, ""

    def write_request(self, data):
        """Write the self-contained packet for this request; return (request path, response path)."""
        request, answer = self.paths(data)
        fsutil.write_text(request, packet.instructions(self.rules) + "\n" + packet.schema_block()
                          + f"\nSave your JSON to: `{answer}`\n\n" + packet.data_block(data))
        return request, answer

    def known(self, data):
        """cached(), after copying in the judgement of identical earlier work where that was chosen."""
        response, problem = self.cached(data)
        if not response and self.prior and self.prior.copy(data, self.paths(data)[1]):
            self.write_request(data)
            response, problem = self.cached(data)
        return response, problem


class HandoffJudge(Judge):
    """Writes a self-contained packet. An agent or assessor writes the JSON response."""

    def judge(self, data, unit):
        response, problem = self.known(data)
        if response:
            return "evaluated", response, ""
        request, answer = self.write_request(data)
        fsutil.ensure_dir(answer.parent)
        message = f"write the response to {answer} (request: {request})"
        return "awaiting_judgement", None, f"{problem}; {message}" if problem else message


class ClaudeCliJudge(Judge):
    """Headless `claude -p` with every tool disabled, run from an empty directory.

    Learner documents are untrusted, so the model must not be able to read, write
    or run anything. This provider sends the extracted evidence to Anthropic.
    """

    def command(self):
        cfg = self.rules["judge"]["claude_cli"]
        exe = shutil.which(cfg.get("command", "claude"))
        if not exe:
            raise config.ConfigError(f"'{cfg.get('command')}' was not found on PATH")
        args = [exe, "-p", "--output-format", "json", "--tools", "", "--strict-mcp-config",
                "--safe-mode", "--disable-slash-commands", "--no-session-persistence",
                "--system-prompt", "You are a strict, fair vocational assessor. Reply with JSON only."]
        if cfg.get("model"):
            args += ["--model", cfg["model"]]
        return args

    def judge(self, data, unit):
        response, _ = self.known(data)
        if response:
            return "evaluated", response, ""
        cfg = self.rules["judge"]["claude_cli"]
        prompt = packet.instructions(self.rules) + "\n" + packet.schema_block() + "\n" + packet.data_block(data)
        args, problem = self.command(), ""
        for _attempt in range(cfg.get("retries", 1) + 1):
            try:
                # Windows can hold the folder briefly after exit; that must not discard the reply.
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as empty:
                    done = subprocess.run(args, input=prompt, capture_output=True, text=True,
                                          encoding="utf-8", errors="replace", cwd=empty,
                                          timeout=cfg.get("timeout_seconds", 600))
                try:
                    envelope = json.loads(done.stdout)
                except ValueError:
                    envelope = None
                if done.returncode != 0 or not isinstance(envelope, dict) or envelope.get("is_error"):
                    # The CLI explains failures in "result"; report that, not the raw envelope.
                    reason = envelope.get("result") if isinstance(envelope, dict) else None
                    raise ValueError(f"claude exited {done.returncode}: "
                                     f"{str(reason or done.stderr or done.stdout)[:400]}")
                match = re.search(r"\{.*\}", envelope.get("result", ""), re.S)
                if not match:
                    raise ValueError("the reply contained no JSON object")
                response = json.loads(match.group(0))
                # This reply can only belong to this request, so identity is stamped here.
                response.update({k: data[k] for k in ("request_hash", "learner_id", "unit_code")})
                schemas.validate(response, "judge_response", "claude reply")
                fsutil.write_json(self.paths(data)[1], response)
                return "evaluated", response, ""
            except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                problem = f"{type(exc).__name__}: {exc}"
        return "judge_error", None, problem


class KeywordJudge(Judge):
    """Offline triage for dry runs. It matches words, it does not assess, so every
    result is provisional and held for assessor review."""

    provisional = True
    STOP = set("describe explain identify evaluate outline state list demonstrate understand "
               "review produce create their which would could should about with from that this "
               "your own using used have when what how and the for are can".split())

    def judge(self, data, unit):
        indicators = {c["id"]: c.get("indicators") for _, c in config.iter_criteria(unit)}
        minimum = self.rules["judge"]["keyword"]["min_hits"]
        criteria = []
        for criterion in data["criteria"]:
            cid = criterion["criterion_id"]
            terms = indicators.get(cid) or sorted(
                {w for w in re.findall(r"[a-z]{4,}", criterion["text"].lower()) if w not in self.STOP})
            patterns = [(t, re.compile(rf"(?<![a-z]){re.escape(t.lower())}", re.I)) for t in terms]
            scored = []
            for item in data["evidence"]:
                for seg in item["segments"]:
                    found = {t for t, p in patterns if p.search(seg["text"])}
                    if found:
                        scored.append((len(found), found, seg, min(
                            m.start() for _, p in patterns if (m := p.search(seg["text"])))))
            scored.sort(key=lambda s: -s[0])
            hits = set().union(*(s[1] for s in scored)) if scored else set()
            if len(hits) >= min(minimum, max(len(terms), 1)):
                verdict = "met"
            else:
                verdict = "cannot_determine" if hits else "not_met"
            citations = []
            for _, _, seg, start in scored[:3]:
                begin = seg["text"].rfind(" ", 0, max(start - 40, 0)) + 1
                citations.append({"segment_id": seg["segment_id"],
                                  "quote": seg["text"][begin:begin + 160].strip()})
            criteria.append({"criterion_id": cid, "verdict": verdict, "citations": citations,
                             "rationale": f"keyword triage only; matched: {sorted(hits)}",
                             "missing_items": [] if verdict == "met" else ["no matching terms found"]})
        response = {"request_hash": data["request_hash"], "learner_id": data["learner_id"],
                    "unit_code": data["unit_code"], "criteria": criteria}
        fsutil.write_json(self.run / "judge" / "keyword" / fsutil.slug(data["unit_code"])
                          / f"{data['learner_id']}.json", response)
        return "evaluated", response, ""


PROVIDERS = {"handoff": HandoffJudge, "claude_cli": ClaudeCliJudge, "keyword": KeywordJudge}


def make_judge(run, rules) -> Judge:
    name = rules["judge"]["provider"]
    if name not in PROVIDERS:
        raise config.ConfigError(f"Unknown judge provider '{name}'. Choose from {sorted(PROVIDERS)}")
    return PROVIDERS[name](run, rules)
