# An API key that stays on your computer

Claude can run on a cluster with an Anthropic API key that is never copied there. HPC Hub keeps the key in your
computer's keyring, and adds it to each request on its way to Anthropic.

## When to use it

It is for API keys, which Anthropic bills by use. A Claude plan signs in on the cluster as before. HPC Hub must stay
open and connected while Claude works. Turn it on in the start window: **Settings for this chat**, **Use an API key that
stays on this computer**.

## How a request travels

1. Claude on the compute node talks to an address on that node (`127.0.0.1`). A small program in the tab listens there
   for as long as the tab lives. It accepts only programs of your own account.
2. It passes the request on to a socket file in `~/.hpc-hub/agent-keys`, a folder only you can open.
3. HPC Hub's SSH connection carries it to your computer. No port is opened on either side.
4. HPC Hub checks the tab's pass and limits, adds the key, and sends the request to `api.anthropic.com`.

## What is checked

| Check | Rule |
| --- | --- |
| Address | Only messages, token counts and the list of models, only at Anthropic |
| Pass | One for each tab and node, random, kept in memory on your computer and in a private file on the cluster |
| Money | 5 dollars for each tab by default, from Anthropic's published prices |
| Time | 8 hours by default |
| Speed | 8 requests at once and 60 a minute for each tab |
| End | Stop, Disconnect, the end of the tab, removing the key, or closing HPC Hub ends the pass |

A lost connection only pauses Claude: it tries again until HPC Hub is connected. **Restart** in the tab gives it a new
pass and goes on with the same chat. Other starts never turn this on by themselves: only a chat that used the key goes
on with it.

HPC Hub's log has the number of requests and the cost of each tab. It never has prompts, answers, passes or keys.

## Limits to know

- This keeps the key off the cluster. It does not hide your work: what Claude reads and writes on the cluster is there,
  and the cluster's administrators can read it, along with the tab's pass while it is valid.
- The cost is an estimate. Answers that are being written when the limit is reached still finish. For a firm limit, set
  one for the key in the Claude Console too.
- The node needs Python 3.6 or later.
- Remote control needs a claude.ai sign-in, so it is off for these tabs.
- One connection to a cluster carries two such links, so Claude can use the key on two nodes at once. An open Desktop
  uses one of the two.

## Where it lives

- `hpc_hub/agents/key_relay.py`: the two programs on the node, and this computer's end of the link
- `hpc_hub/agents/key_proxy.py`: passes, limits, prices, and the requests to Anthropic
- `hpc_hub/agents/key_links.py`: the keyring, and keeping one link to each node
- `hpc_hub/api/methods/agent_keys.py`: what the window calls
- `app/src/components/tools/start/KeyPart.tsx`: the settings
