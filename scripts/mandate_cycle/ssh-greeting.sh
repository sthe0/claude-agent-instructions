# Source this from the user's login profile. Keep remote commands, file transfers
# and nested shells silent. A failed or slow GitHub query must leave a usable shell.
case $- in
    *i*)
        if [ -n "${SSH_CONNECTION-}" ] && [ -n "${SSH_TTY-}" ] &&
           [ -z "${TMUX-}${STY-}${SSH_ORIGINAL_COMMAND-}${BASH_EXECUTION_STRING-}" ] &&
           [ -t 0 ] && [ -t 1 ] && [ "${CORE_PRS_SHOWN_TTY-}" != "$SSH_TTY" ] &&
           [ -x "$HOME/.local/bin/nightly-prs" ]; then
            export CORE_PRS_SHOWN_TTY="$SSH_TTY"
            timeout -k 1s 3s "$HOME/.local/bin/nightly-prs" --motd || :
        fi
        ;;
esac
