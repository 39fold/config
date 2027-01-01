# config

A set of utilities and configurations that make my life easier

## `opencode_setup.sh`

Configure OpenCode V2 for Ollama over SSH. Requires Zsh, Python 3 and SSH.

1. Run `zsh opencode_setup.sh` to configure or reuse the SSH host `server`.
2. Before model selection, run `ssh -fN server` in another terminal if the
   tunnel to `127.0.0.1:11434` is closed. Keep it open while using OpenCode.
3. Generate `opencode.json`, optionally with `AGENTS.md`. Press Enter for
   recommended models or choose `2` to select Plan and Build manually.
4. Press Enter for each model’s maximum context. **Large windows can exhaust
   server memory.** Enter a smaller size both models support, or start setup
   with `OPENCODE_CONTEXT_LENGTH=65536 zsh opencode_setup.sh`.

| Mode            | Recommendation                               | Permissions                                |
| --------------- | -------------------------------------------- | ------------------------------------------ |
| Build (default) | Favours larger models and coding specialists | Edits files and asks before shell commands |
| Plan            | Favours thinking support, then model size    | Read and search only                       |

Setup configures every tag with completion, tools and a known context maximum.
It uses the served context, temperature `0.2` and medium thinking where
supported. Only the selected models get verified context aliases. Switch with
`/models` and check the loaded context with `ollama ps` on the server.

OpenCode discovers new models automatically. Rerun setup to refresh settings and
recommendations. Files go in `~/.config/opencode/` or
`$XDG_CONFIG_HOME/opencode/` if set. Setup backs up legacy
`~/.opencode/opencode.json` after successful generation.

Run regression tests with `python3 -B -m unittest discover -s tests -v`.

## `ocr.sh`[^1]

Small shell script that extracts text from images using "llama 3.2". Requires
[ollama](https://ollama.com/) and
[llama3.2-vision](https://ollama.com/library/llama3.2-vision)

## `stt.sh`[^1]

Transcribe video or audio. Requires
[whisper-standalone-win](https://github.com/Purfview/whisper-standalone-win)

## `tts.sh`

Convert text to speech using voice models. Requires
[Piper TTS](https://github.com/rhasspy/piper) and optionally
[ffmpeg](https://ffmpeg.org/) for MP3 conversion.

## `todo.sh`

Create a simple to-do list. `.zshrc` already contains a simple function
([thanks to Chris Albon](https://bsky.app/profile/chrisalbon.com/post/3ld24aoq4ik2p))
that does a simpler form of what `todo.sh` can do. It's always a good idea to
[keep a work log](https://www.youtube.com/watch?v=HiF83i1OLOM).

## `cmdollama.sh`

Generate Unix commands using [ollama](https://ollama.com/) with
[granite3.1-dense:8b](https://www.ollama.com/library/granite3.1-dense). Inspired
by [llmpeg](https://github.com/jjcm/llmpeg)

## `.tmux.conf`

[tmux](https://github.com/tmux/tmux/wiki) colour configuration for Neovim
sessions. Save it under `$HOME`.

## `.zshrc`

[Zsh](https://www.zsh.org/) configuration with
[asdf](https://github.com/asdf-vm/asdf), [nvm](https://github.com/nvm-sh/nvm),
and [uv](https://docs.astral.sh/uv/) settings. Requires
[Oh My Zsh](https://ohmyz.sh/); [Glow](https://github.com/charmbracelet/glow) is
optional. The `yt-dlp` helpers require Node.js 22 or newer. Save it under
`$HOME`.

The `ls` wrapper uses GNU `ls` and its normal `LS_COLORS` colours. Bare `ls`
in a terminal inside a working tree shows Git status followed by one entry per
line, with Git-ignored files and directories greyed out. GNU `ls` handles filename
quoting and file-type colours. Options, paths and redirected output use the normal
listing without Git annotations; explicit `--color` options override the default
`--color=auto`.

## `kitty.conf`

[kitty](https://sw.kovidgoyal.net/kitty/) terminal. Requires
[Fira Code](https://github.com/tonsky/FiraCode). It can be saved under
`$HOME/.config/kitty/` or `$HOME`

## Modelfile

Example of an [ollama](https://ollama.com/) model file for creating a coder
model based on quantised "Qwen 2.5 coder"
[qwen2.5-coder:14b-instruct-q4_K_M](https://ollama.com/library/qwen2.5-coder:14b-instruct-q4_K_M)

## `settings.json`

My settings for [Zed](https://zed.dev/) editor

## `.gitconfig`

Convenient configuration for git

---

[^1]:
    Note that small shell scripts could be converted to shell functions that can
    live under `.zshrc`
