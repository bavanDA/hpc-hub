# HPC Hub use cases

HPC Hub is a free, open source desktop app for Windows, macOS and Linux that connects to university HPC clusters running Slurm. You can look around in the
[demo](https://hpchub.staylazy.app/demo/) without a cluster.

## You want to give an agent a long task and check back tomorrow

Start Claude, Codex, Cursor or Antigravity on a compute node next to your code and data. The chat shows when the job ends and how much time is left, and the session runs until then even if you close your laptop.

[One customer ran Claude Opus 5.5 overnight, and it stayed on task for over 18 hours across six repositories](https://www.anthropic.com/claude-opus-5-5). [Claude Fable 5.2 agents worked around the clock for eight days on a prototype operating system](https://www.anthropic.com/claude-fable-and-mythos-5-2), and [GPT-5.1-Codex-Max worked on tasks for more than 24 hours](https://openai.com/index/gpt-5-1-codex-max/).

<table>
  <tr>
    <td width="50%" valign="top"><img src="use-cases/overnight.png" alt="An agent working in the chat, with the node's time left" width="100%"></td>
    <td width="50%" valign="top"><img src="use-cases/overnight.gif" alt="An agent working in the chat, with the node's time left" width="100%"></td>
  </tr>
</table>

## You want your agent to work with GitHub

Open Tools to install `gh`, GitHub's command-line tool, in your home folder without administrator access. Tools starts GitHub sign-in and sets your Git name and email. You can then ask your agent to clone a repository, commit and push changes, or open a pull request.

<img src="use-cases/github.png" alt="Tools with GitHub's gh signed in" width="760">

## You want to chat with your agent instead of using a terminal

Open Claude, Codex, Cursor or Antigravity in the chat view. Type a message, read replies, paste pictures or use buttons to answer the agent's questions. Click once to switch to the terminal with the same agent still running.

<table>
  <tr>
    <td width="50%" valign="top"><img src="use-cases/chat.png" alt="Claude in the chat view" width="100%"></td>
    <td width="50%" valign="top"><img src="use-cases/chat.gif" alt="Claude in the chat view" width="100%"></td>
  </tr>
</table>

## You want to keep working when your cluster is down before a deadline

Check the cluster card for a maintenance notice, hours if the cluster provides them, and a Details link. Request service units on another cluster through [ACCESS](https://allocations.access-ci.org), then add that cluster in HPC Hub. Open Projects to copy your project to the new cluster, and use Globus for large datasets if needed. Your project's Claude chats come along, so the agent can pick up where it stopped.

<table>
  <tr>
    <td width="50%" valign="top"><img src="use-cases/down.png" alt="A cluster card that says the cluster is down for maintenance" width="100%"></td>
    <td width="50%" valign="top"><img src="use-cases/copy.gif" alt="Copying a project and its Claude chats to another cluster" width="100%"></td>
  </tr>
</table>

## You want to edit code on the cluster without setting anything up

Open the Code page to edit files right on the cluster. When you edit a Slurm script, you get checks and hints. You can also open VS Code on a compute node in one click.

<img src="use-cases/code.png" alt="A Slurm script open on the Code page" width="760">
