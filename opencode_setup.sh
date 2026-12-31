#!/usr/bin/env zsh
set -euo pipefail

echo "=== OpenCode V2 + Ollama Server Setup ==="

# --- SSH setup ---
SSH_CONFIG=$HOME/.ssh/config
CONFIGURE_SSH=true
if grep -Eiq '^[[:space:]]*Host([[:space:]]+|[[:space:]]*=[[:space:]]*)server[[:space:]]*(#.*)?$' "$SSH_CONFIG" 2>/dev/null; then
    echo "Existing 'Host server' entry found in ~/.ssh/config."
    read "REPLY?Reuse existing SSH config? [Y/n]: "
    [[ "$REPLY" =~ ^[Nn]$ ]] || CONFIGURE_SSH=false
fi

if [[ $CONFIGURE_SSH == true ]]; then
    read "SERVER_IP?Server IP: "
    read "SERVER_USER?SSH username: "
    read "SSH_KEY_PATH?SSH key path [~/.ssh/id_server]: "
    SSH_KEY_PATH=${SSH_KEY_PATH:-$HOME/.ssh/id_server}
    if [[ "$SSH_KEY_PATH" == '~/'* ]]; then
        SSH_KEY_PATH="$HOME/${SSH_KEY_PATH#\~/}"
    fi

    mkdir -p -m 700 "$HOME/.ssh"
    [[ -f "$SSH_KEY_PATH" ]] || ssh-keygen -t ed25519 -f "$SSH_KEY_PATH" -C "server"
    ssh-copy-id -i "$SSH_KEY_PATH" "${SERVER_USER}@${SERVER_IP}"

    # Replace only standalone Host server blocks, preserving Host/Match order.
    python3 - "$SSH_CONFIG" "$SERVER_IP" "$SERVER_USER" "$SSH_KEY_PATH" <<'SSH_PY'
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

path = Path(sys.argv[1]).resolve()
lines = path.read_text().splitlines(keepends=True) if path.exists() else []
boundary = re.compile(r'^\s*(?:Host|Match)(?:\s+|=)', re.IGNORECASE)
server = re.compile(r'^\s*Host(?:\s*=\s*|\s+)server\s*(?:#.*)?$', re.IGNORECASE)
starts = [i for i, line in enumerate(lines) if boundary.match(line)]
ends = starts[1:] + [len(lines)]
blocks = [(start, end) for start, end in zip(starts, ends) if server.match(lines[start])]

def quoted(value):
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'

block = f'''Host server
    HostName {quoted(sys.argv[2])}
    User {quoted(sys.argv[3])}
    IdentityFile {quoted(sys.argv[4])}
    LocalForward 127.0.0.1:11434 127.0.0.1:11434
    ServerAliveInterval 60
    ServerAliveCountMax 3
\n'''
if blocks:
    for start, end in reversed(blocks):
        lines[start:end] = [block] if start == blocks[0][0] else []
else:
    position = starts[0] if starts else len(lines)
    if position and not lines[position - 1].endswith('\n'):
        lines[position - 1] += '\n'
    lines[position:position] = [block]

mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as output:
    temporary = output.name
    try:
        os.fchmod(output.fileno(), mode)
        output.write(''.join(lines))
        output.close()
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
SSH_PY
fi

OPENCODE_CONFIG_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/opencode
AGENTS_CONFIG_DIR=$OPENCODE_CONFIG_DIR
LEGACY_OPENCODE_CONFIG=$HOME/.opencode/opencode.json
mkdir -p "$OPENCODE_CONFIG_DIR"

# --- File selection ---
echo ""
echo "Which config(s) would you like to generate?"
echo "  1) opencode.json"
echo "  2) AGENTS.md"
echo "  3) Both"
read "FILE_CHOICE?Select [1-3]: "

GEN_OPENCODE=false
GEN_AGENTS=false
case "$FILE_CHOICE" in
    1) GEN_OPENCODE=true ;;
    2) GEN_AGENTS=true ;;
    3) GEN_OPENCODE=true; GEN_AGENTS=true ;;
    *) echo "Invalid choice. Exiting."; exit 1 ;;
esac

# --- Regeneration prompts ---
if [[ $GEN_OPENCODE == true && ( -f $OPENCODE_CONFIG_DIR/opencode.json || -f $LEGACY_OPENCODE_CONFIG ) ]]; then
    echo "Existing OpenCode config found. Legacy configs will be backed up after generation."
    read "REPLY?Regenerate $OPENCODE_CONFIG_DIR/opencode.json? [y/N]: "
    [[ "$REPLY" =~ ^[Yy]$ ]] || GEN_OPENCODE=false
fi

if [[ $GEN_AGENTS == true && -f $AGENTS_CONFIG_DIR/AGENTS.md ]]; then
    read "REPLY?AGENTS.md already exists. Regenerate? [y/N]: "
    [[ "$REPLY" =~ ^[Yy]$ ]] || GEN_AGENTS=false
fi

if [[ $GEN_OPENCODE == false && $GEN_AGENTS == false ]]; then
    echo "Nothing to generate. Exiting."
    exit 0
fi

# --- Model selection and opencode.json ---
if [[ $GEN_OPENCODE == true ]]; then
    # Keep stdin for prompts on fd 3 while Python reads the program from stdin.
    python3 - "$OPENCODE_CONFIG_DIR/opencode.json" 3<&0 <<'PY'
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import urllib.request

sys.stdin = os.fdopen(3)
BASE_URL = 'http://127.0.0.1:11434'
ALIAS_SUFFIX = re.compile(r'-opencode-(?:[0-9]+k|[0-9]+tokens)(?=:|$)')
DISCOVERY_ERRORS = (OSError, HTTPException, ValueError)


def fail(message):
    sys.exit(f'ERROR: {message}')


def prompt(message):
    try:
        return input(message).strip()
    except EOFError:
        fail('Incomplete model selection')


def api(path, payload=None):
    request = urllib.request.Request(
        BASE_URL + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={'Content-Type': 'application/json'},
    )
    with urllib.request.urlopen(request, timeout=60 if path == '/api/create' else 15) as response:
        result = json.load(response)
    if not isinstance(result, dict) or result.get('error'):
        raise ValueError(f'invalid response from {path}')
    return result


def positive_int(value):
    return type(value) is int and value > 0


def context_maximum(info):
    metadata = info.get('model_info') or {}
    arch = metadata.get('general.architecture')
    maximum = metadata.get(f'{arch}.context_length')
    if positive_int(maximum):
        return maximum
    maximum = (info.get('details') or {}).get('context_length')
    if positive_int(maximum):
        return maximum
    # Some custom models omit the architecture. Never guess between encoders.
    lengths = {v for k, v in metadata.items() if k.endswith('.context_length') and positive_int(v)}
    if len(lengths) == 1:
        return lengths.pop()
    raise ValueError('missing or ambiguous context maximum')


def parameter_count(info, tag):
    count = (info.get('model_info') or {}).get('general.parameter_count')
    if positive_int(count):
        return count
    for source in (info, tag):
        details = source.get('details')
        if not isinstance(details, dict):
            continue
        size = details.get('parameter_size')
        match = re.fullmatch(r'(\d+(?:\.\d+)?)\s*([KMBT])', str(size).strip().upper())
        if match:
            return int(Decimal(match[1]) * 1000 ** ('KMBT'.index(match[2]) + 1))
    return 0


def thinking_effort(info):
    # /v1/chat/completions maps medium to enabled for boolean-only models.
    values = (info.get('thinking') or {}).get('values') or []
    if not isinstance(values, list):
        raise ValueError('invalid thinking controls')
    if not values:
        return 'medium' if 'thinking' in info['capabilities'] else None
    levels = [v for v in values if isinstance(v, str) and v.isprintable() and v not in ('none', 'off')]
    if not levels:
        return 'medium' if True in values else None
    for level in ('medium', 'normal', 'balanced', 'low', 'high'):
        if level in levels:
            return level
    return levels[(len(levels) - 1) // 2]


def saved_context(value):
    # Ollama can format num_ctx as 1.048576e+06. Never round a fractional value.
    try:
        number = Decimal(value)
    except (InvalidOperation, TypeError):
        return None
    if number.is_finite() and 0 < number <= sys.maxsize and number == number.to_integral_value():
        return int(number)
    return None


def inspect_model(mid, tag=None):
    info = api('/api/show', {'model': mid})
    capabilities = info.get('capabilities')
    if not isinstance(capabilities, list) or not all(c in capabilities for c in ('completion', 'tools')):
        raise ValueError('requires both completion and tools')
    for field in ('model_info', 'details', 'thinking'):
        if info.get(field) is not None and not isinstance(info[field], dict):
            raise ValueError(f'invalid {field}')
    settings = info.get('parameters') or ''
    if not isinstance(settings, str):
        raise ValueError('invalid model parameters')
    num_ctx = None
    for line in settings.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[0] == 'num_ctx':
            num_ctx = parts[1]
    return {
        'maximum': context_maximum(info),
        'parameters': parameter_count(info, tag or {}),
        'effort': thinking_effort(info),
        'serving': info.get('serving_context_length'),
        'num_ctx': num_ctx,
    }


def discover():
    print('Checking installed Ollama models...', flush=True)
    tags = api('/api/tags').get('models')
    if not isinstance(tags, list):
        fail('Invalid Ollama /api/tags model list')
    models = {}
    for tag in tags:
        mid = (tag.get('name') or tag.get('model')) if isinstance(tag, dict) else None
        if not isinstance(mid, str) or not re.fullmatch(r'[a-zA-Z0-9_./:-]+', mid):
            print('Skipping invalid Ollama model name', file=sys.stderr)
            continue
        if mid in models:
            continue
        try:
            models[mid] = inspect_model(mid, tag)
        except DISCOVERY_ERRORS as error:
            print(f'Skipping {mid}: {error}', file=sys.stderr)
            continue
        model = models[mid]
        size = f"{model['parameters'] / 1e9:.3g}B" if model['parameters'] else 'size unknown'
        print(f"{len(models)}) {mid} ({size}, max {model['maximum']}, "
              f"thinking {model['effort'] or 'unsupported'})")
    if not models:
        fail('No Ollama models with completion, tools and a usable context maximum')
    return models


def recommend(models, role):
    def rank(mid):
        model = models[mid]
        thinking = bool(model['effort'])
        coder = re.search(r'(?:^|[./:_-])(?:code|coding|starcoder)', mid.lower())
        # A coding specialization breaks close contests without making a tiny
        # coder outrank a much larger general model. Size is a heuristic.
        size = model['parameters'] * (1.25 if role == 'build' and coder else 1)
        return (role == 'plan' and thinking, size, thinking, model['maximum'])

    originals = [mid for mid in models if not ALIAS_SUFFIX.search(mid)]
    return max(sorted(originals or models), key=rank)


def select(models):
    plan = recommend(models, 'plan')
    build = recommend(models, 'build')
    print(f'Recommended PLAN:  {plan}\nRecommended BUILD: {build}')
    choice = prompt('1) Use recommendations [default]  2) Choose manually: ')
    if choice in ('', '1'):
        return build, plan
    if choice != '2':
        fail('Invalid choice')

    def manual(role):
        index = prompt(f'Select {role} model number: ')
        if not index.isdecimal() or len(index) > 10 or not 1 <= int(index) <= len(models):
            fail('Invalid model selection: use a number from the list')
        return list(models)[int(index) - 1]

    plan = manual('PLAN')
    return manual('BUILD'), plan


def choose_contexts(selected):
    print("Larger contexts require more server memory. Use max for each model's maximum.")
    choice = os.environ.get('OPENCODE_CONTEXT_LENGTH') or prompt('Context tokens or max [max]: ')
    choice = choice.strip().lower() or 'max'
    if choice != 'max' and (not choice.isdecimal() or len(choice) > 16 or int(choice) <= 0):
        fail('Context must be a positive token count or max')
    contexts = {}
    for mid, model in selected.items():
        maximum = model['maximum']
        context = maximum if choice == 'max' else int(choice)
        if context > maximum:
            fail(f'{mid} supports at most {maximum} context tokens; requested {context}')
        contexts[mid] = context
    return contexts


def model_entry(model):
    # The OpenAI-compatible endpoint cannot change Ollama's context size.
    # Let native discovery handle older servers with no known serving limit.
    context = model['serving']
    if not positive_int(context):
        context = saved_context(model['num_ctx'])
    entry = {}
    if context:
        entry['limit'] = {'context': min(context, model['maximum'])}
    if model['effort']:
        entry['body'] = {'reasoning_effort': model['effort']}
    return entry


def prepare_alias(mid, model, context):
    name, _, tag = mid.rpartition(':')
    if not name or '/' in tag:
        name, tag = mid, 'latest'
    name = ALIAS_SUFFIX.sub('', name)
    suffix = f'{context // 1024}k' if context % 1024 == 0 else f'{context}tokens'
    alias = f'{name}-opencode-{suffix}:{tag}'
    if alias != mid:
        print(f'Preparing {alias} from {mid} with num_ctx={context}', flush=True)
        result = api('/api/create', {
            'model': alias,
            'from': mid,
            'parameters': {'num_ctx': context},
            'stream': False,
        })
        if result.get('status') != 'success':
            fail(f'Creating {alias} did not report success')
        model = inspect_model(alias)
    if context > model['maximum']:
        fail(f'{alias} no longer supports {context} tokens')
    reported_context = model['num_ctx']
    if saved_context(reported_context) != context:
        fail(f'{alias} did not retain num_ctx={context} (reported: {reported_context!r}); '
             'choose the original model and retry')
    if positive_int(model['serving']) and model['serving'] != context:
        fail(f"{alias} serves {model['serving']} tokens, expected {context}. Check Ollama's context settings.")
    return alias, model


def configure():
    models = discover()
    build, plan = select(models)
    selected = {mid: models[mid] for mid in (build, plan)}
    contexts = choose_contexts(selected)
    # The inventory can change while the menu is open. Check both sources
    # before creating any aliases, including when reusing a setup alias.
    for mid, model in selected.items():
        try:
            current = inspect_model(mid)
        except DISCOVERY_ERRORS as error:
            fail(f'Cannot recheck {mid}: {error}. Rerun setup.')
        if current['maximum'] != model['maximum'] or current['effort'] != model['effort']:
            fail(f'{mid} changed during model selection. Rerun setup.')
        models[mid] = current
    aliases = {}
    for mid, context in contexts.items():
        alias, model = prepare_alias(mid, models[mid], context)
        models[alias] = model
        aliases[mid] = 'ollama/' + alias
    entries = {mid: model_entry(model) for mid, model in sorted(models.items())}
    return aliases[build], aliases[plan], entries


try:
    build, plan, entries = configure()
except DISCOVERY_ERRORS as error:
    fail(f'Ollama setup failed: {error}. Check the SSH tunnel (ssh -fN server) and retry.')

# V2 appends agent permissions after global rules. Keep build overrides narrow
# so broad agent rules cannot override the shared environment/lock-file guards.
config = {
    "$schema": "https://opencode.ai/config.json",
    "model": build,
    "providers": {
        "ollama": {
            "name": "Ollama (server)",
            "settings": {"baseURL": BASE_URL + "/v1"},
            "body": {"temperature": 0.2},
            "models": entries,
        }
    },
    "permissions": [
        { "action": "edit", "resource": "*", "effect": "allow" },
        { "action": "edit", "resource": "*.lock", "effect": "deny" },
        { "action": "edit", "resource": "*.env", "effect": "deny" },
        { "action": "edit", "resource": "*.env.*", "effect": "deny" },
        { "action": "shell", "resource": "*", "effect": "ask" },
        { "action": "shell", "resource": "git commit *", "effect": "deny" },
        { "action": "shell", "resource": "git reset *", "effect": "deny" },
        { "action": "shell", "resource": "rm *", "effect": "deny" },
        { "action": "read", "resource": "*", "effect": "allow" },
        { "action": "read", "resource": "*.env", "effect": "deny" },
        { "action": "read", "resource": "*.env.*", "effect": "deny" },
        { "action": "webfetch", "resource": "*", "effect": "ask" },
        { "action": "external_directory", "resource": "*", "effect": "deny" }
    ],
    "agents": {
        "build": {
            "model": build,
            "mode": "primary",
            "description": "Development agent with safety guardrails",
            "steps": 100,
            "permissions": [
                { "action": "shell", "resource": "git push *", "effect": "deny" }
            ]
        },
        "plan": {
            "model": plan,
            "mode": "primary",
            "description": "Read-only analysis and planning",
            "steps": 100,
            "permissions": [
                { "action": "edit", "resource": "*", "effect": "deny" },
                { "action": "shell", "resource": "*", "effect": "deny" },
                { "action": "subagent", "resource": "*", "effect": "deny" }
            ]
        }
    }
}

path = Path(sys.argv[1])
with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as output:
    try:
        json.dump(config, output, indent=4)
        output.write('\n')
        output.close()
        os.replace(output.name, path)
    finally:
        if os.path.exists(output.name):
            os.unlink(output.name)
print(f'Written: {path} ({len(entries)} Ollama models, build: {build}, plan: {plan})')
PY
    if [[ -f "$LEGACY_OPENCODE_CONFIG" && ! "$LEGACY_OPENCODE_CONFIG" -ef "$OPENCODE_CONFIG_DIR/opencode.json" ]]; then
        LEGACY_BACKUP=$(mktemp "${LEGACY_OPENCODE_CONFIG}.backup.XXXXXX")
        mv "$LEGACY_OPENCODE_CONFIG" "$LEGACY_BACKUP"
        echo "Legacy config backed up: $LEGACY_BACKUP"
    fi
fi

# --- Generate AGENTS.md ---
if [[ $GEN_AGENTS == true ]]; then
    cat > "$AGENTS_CONFIG_DIR/AGENTS.md" <<'EOF'
# Agent Guidelines

## build
- You are a careful, precise coding agent.
- Always explain changes before making them.
- Never commit or push without explicit user approval.
- Prefer small, focused edits over large rewrites.

## plan
- You are a read-only analysis and planning agent.
- Never edit files or run destructive commands.
- Produce clear, structured plans with explicit reasoning.
- Flag risks and trade-offs before recommending an approach.
EOF
    echo "Written: $AGENTS_CONFIG_DIR/AGENTS.md"
fi
