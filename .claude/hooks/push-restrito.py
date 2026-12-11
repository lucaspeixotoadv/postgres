#!/usr/bin/env python3
"""PreToolUse (Bash): recusa o push de git para branch fora da lista do repositório.

Uso no .claude/settings.json: push-restrito.py <branch> [<branch> ...], com os branches que
recebem push neste repositório. As regras de branch de cada repositório estão no CLAUDE.md
ou no AGENTS.md dele.

O ambiente de nuvem pede às sessões que trabalhem num branch próprio, e cada push desses
deixa um branch novo no GitHub. O hook lê o comando, acha cada `git push` (também dentro de
comandos encadeados com &&, ;, || ou |) e só o deixa passar quando todo destino está na
lista. `git push` sem destino, ou com destino HEAD, passa só quando o branch atual está na
lista. O push feito em outro repositório, por `cd` ou por `git -C`, fica com as regras
daquele repositório.

Saída 2 recusa a chamada e devolve a mensagem do stderr à sessão.
"""
import json
import os
import re
import shlex
import subprocess
import sys

PERMITIDOS = set(sys.argv[1:])

# Opções do `git` que consomem o argumento seguinte.
OPCOES_GIT_COM_VALOR = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
# Opções do `git push` que consomem o argumento seguinte.
OPCOES_PUSH_COM_VALOR = {"--repo", "-o", "--push-option", "--receive-pack", "--exec"}
# Opções do `git push` que atingem branches além dos nomeados.
OPCOES_PUSH_PROIBIDAS = {"--all", "--mirror", "--tags", "--delete", "-d", "--prune"}
REDIRECIONAMENTO = re.compile(r"^(\d*|&)?[<>]")


def mensagem():
    lista = ", ".join(sorted(PERMITIDOS))
    exemplo = sorted(PERMITIDOS)[0]
    return (
        f"Push recusado: neste repositório o push vai só para {lista} (regras de branch do "
        f"CLAUDE.md ou do AGENTS.md), e nenhum branch novo é criado no GitHub. "
        f"Use `git push origin HEAD:{exemplo}`."
    )


def git(cwd, *args):
    try:
        return subprocess.run(
            ["git", *args], cwd=cwd or None, capture_output=True, text=True, timeout=5,
        ).stdout.strip()
    except Exception:
        return ""


def mesmo_repositorio(cwd):
    projeto = os.environ.get("CLAUDE_PROJECT_DIR", "")
    if not projeto:
        return True
    raiz_projeto = git(projeto, "rev-parse", "--show-toplevel")
    raiz_alvo = git(cwd, "rev-parse", "--show-toplevel")
    return not raiz_alvo or not raiz_projeto or raiz_alvo == raiz_projeto


def push_permitido(args, cwd):
    """args: os argumentos depois de `push`."""
    posicionais = []
    i = 0
    while i < len(args):
        a = args[i]
        # Redirecionamento do shell (2>&1, >/dev/null, 2> arquivo) não é argumento do push.
        if REDIRECIONAMENTO.match(a):
            i += 2 if re.fullmatch(r"(\d*|&)?[<>]{1,2}", a) else 1
            continue
        if a in OPCOES_PUSH_COM_VALOR:
            i += 2
            continue
        if a.startswith("-"):
            if a in OPCOES_PUSH_PROIBIDAS:
                return False
            i += 1
            continue
        posicionais.append(a)
        i += 1
    refspecs = posicionais[1:]
    atual = git(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    if not refspecs:
        return atual in PERMITIDOS
    for r in refspecs:
        r = r.lstrip("+")
        destino = r.split(":", 1)[1] if ":" in r else r
        destino = destino.removeprefix("refs/heads/")
        if destino == "HEAD":
            destino = atual
        if destino not in PERMITIDOS:
            return False
    return True


def resolver(base, caminho):
    caminho = os.path.expanduser(caminho)
    return os.path.normpath(os.path.join(base or os.getcwd(), caminho))


def conferir(tokens, cwd):
    """Confere um comando simples. Devolve (permitido, diretório depois do comando)."""
    if tokens and tokens[0] == "cd":
        return True, resolver(cwd, tokens[1]) if len(tokens) > 1 else os.path.expanduser("~")
    for inicio, t in enumerate(tokens):
        if t == "git" or t.endswith("/git"):
            break
    else:
        return True, cwd
    alvo = cwd
    i = inicio + 1
    while i < len(tokens):
        a = tokens[i]
        if a == "-C" and i + 1 < len(tokens):
            alvo = resolver(alvo, tokens[i + 1])
        if a in OPCOES_GIT_COM_VALOR:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        break
    if i < len(tokens) and tokens[i] == "push" and mesmo_repositorio(alvo):
        return push_permitido(tokens[i + 1:], alvo), cwd
    return True, cwd


def sem_heredoc(comando):
    """Tira o corpo dos heredocs (<<EOF ... EOF), que é texto e não comando."""
    linhas = comando.split("\n")
    saida = []
    fim = None
    for linha in linhas:
        if fim is not None:
            if linha.strip() == fim:
                fim = None
            continue
        saida.append(linha)
        m = re.search(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1", linha)
        if m:
            fim = m.group(2)
    return "\n".join(saida)


def comandos_simples(comando):
    """Divide o comando nos operadores do shell (&&, ||, |, ;, &, quebra de linha), respeitando
    as aspas, e tira os redirecionamentos (2>&1, > arquivo)."""
    comando = sem_heredoc(comando)
    lexer = shlex.shlex(comando, posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = comando.split()
    atual = []
    pular = False
    for t in tokens:
        if pular:
            pular = False
            continue
        if t and set(t) <= set(";|&\n()"):
            if atual:
                yield atual
            atual = []
        elif t and set(t) <= set("<>&"):
            if atual and atual[-1].isdigit():
                atual.pop()
            pular = True
        else:
            atual.append(t)
    if atual:
        yield atual


def main():
    try:
        dados = json.load(sys.stdin)
    except Exception:
        return 0
    comando = (dados.get("tool_input") or {}).get("command") or ""
    if not PERMITIDOS or not re.search(r"\bpush\b", comando):
        return 0
    cwd = dados.get("cwd") or os.getcwd()
    for tokens in comandos_simples(comando):
        permitido, cwd = conferir(tokens, cwd)
        if not permitido:
            print(mensagem(), file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
