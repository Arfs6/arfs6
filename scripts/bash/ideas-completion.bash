# Bash completion for ideas CLI.

_ideas_slugs() {
  local mount="${IDEAS_MOUNT:-$HOME/ideas}"
  command mountpoint -q -- "$mount" 2>/dev/null || return 0
  ideas list --json 2>/dev/null | python3 -c 'import json,sys
try:
    data=json.load(sys.stdin)
    for item in data:
        s=item.get("slug")
        if isinstance(s,str):
            print(s)
except Exception:
    pass' 2>/dev/null
}

_ideas_completion() {
  local cur prev words cword
  _init_completion || return

  local commands="init unlock lock status list show search new edit deps capture"
  local global_opts="--repo --mount --state-dir --lease-minutes --no-sync -h --help"

  if [[ $cword -eq 1 ]]; then
    COMPREPLY=( $(compgen -W "$commands $global_opts" -- "$cur") )
    return
  fi

  local cmd="${words[1]}"
  case "$prev" in
    --status) COMPREPLY=( $(compgen -W "seed developing ready parked done" -- "$cur") ); return ;;
    --polisher) COMPREPLY=( $(compgen -W "opencode codex" -- "$cur") ); return ;;
    --repo|--mount|--state-dir|--model|--whisper-bin) _filedir; return ;;
  esac

  case "$cmd" in
    show)
      if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "--raw --path --json --help -h" -- "$cur") )
      else
        COMPREPLY=( $(compgen -W "$(_ideas_slugs)" -- "$cur") )
      fi
      ;;
    edit)
      if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "--help -h" -- "$cur") )
      else
        COMPREPLY=( $(compgen -W "$(_ideas_slugs)" -- "$cur") )
      fi
      ;;
    deps)
      local sub="${words[2]}"
      if [[ $cword -eq 2 ]]; then
        COMPREPLY=( $(compgen -W "show add remove" -- "$cur") )
      elif [[ "$sub" == "show" || "$sub" == "add" || "$sub" == "remove" ]]; then
        if [[ "$cur" == -* ]]; then
          COMPREPLY=( $(compgen -W "--json --help -h" -- "$cur") )
        else
          COMPREPLY=( $(compgen -W "$(_ideas_slugs)" -- "$cur") )
        fi
      fi
      ;;
    list)
      COMPREPLY=( $(compgen -W "--status --tag --long --json --help -h $global_opts" -- "$cur") )
      ;;
    capture)
      if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "--title --status --tag --depends-on --keep-audio --no-polish --polisher --yes --model --whisper-bin --agent --help -h" -- "$cur") )
      else
        _filedir
      fi
      ;;
    new)
      COMPREPLY=( $(compgen -W "--title --slug --status --tag --depends-on --body --no-edit --help -h" -- "$cur") )
      ;;
    search)
      COMPREPLY=( $(compgen -W "--status --tag --json --help -h" -- "$cur") )
      ;;
    unlock)
      COMPREPLY=( $(compgen -W "--minutes --help -h" -- "$cur") )
      ;;
    status)
      COMPREPLY=( $(compgen -W "--json --help -h" -- "$cur") )
      ;;
    lock)
      COMPREPLY=( $(compgen -W "--quiet --help -h" -- "$cur") )
      ;;
    *)
      COMPREPLY=( $(compgen -W "$global_opts" -- "$cur") )
      ;;
  esac
}

complete -F _ideas_completion ideas
