# Terminals

Open a terminal to run commands on your cluster and come back to the same session later. Each terminal is a tmux session: it keeps running after you close the tab or the app, and it stops when you stop the session or when its compute job ends.

## Open a terminal

Choose a name, where the terminal runs, and the folder it starts in.

1. Select **Terminal** on a cluster card, or **New terminal** on the **Terminals** page.
2. Set **Name** to any name you want. It starts as the time, like *Terminal 14:05*.
3. Set **Run on** to **Login node** or your compute node.
4. Set **Start in** to the folder you want. Leave it empty to start in your home folder.
5. Select **Open terminal**.

## Login node or compute node

The login node is shared. Use it to edit files, move files, and submit jobs. Run builds, installs, and scripts on your compute node, within the resources your job has.

A terminal on a compute node stops when the node's time is up. Check the time left on the card before a long install.

## Sessions keep running

The **Sessions** list on the **Terminals** page shows every session on each connected cluster, including tmux and screen sessions you started yourself. Select a session to open it again. To make the list wider or narrower, rest the pointer on its right edge for a moment, then drag; double-click the edge for the usual width.

Open tabs share the strip at the top. When there are too many to fit, an arrow at each end shows that more tabs are past it and scrolls to them. The mouse wheel over the strip scrolls it too, and so does its scrollbar, which appears while the pointer is over the strip. Every scrollbar in HPC Hub works that way: thin, and shown only while the pointer is over what scrolls.

To rename or stop a session:

1. Open its **⋮** menu.
2. Select **Rename** or **Stop session**.

**Stop session** asks you first.

!!! note

    If the cluster says "tmux is not installed here", sessions can't be kept there.

### A tab in its own window

To watch two sessions at once, or to put one on another screen, give a tab a window of its own. Drag the tab out of the HPC Hub window and let go, or open the tab's **⋮** menu and select **Open in its own window**. The new window shows that tab only. The session keeps running, and nothing asks you to sign in again.

Close that window and the tab comes back to the main window, or drag the bar at the top of the tab window onto the main window's tab strip: the strip shows the tab is about to come back, and letting go there brings it. Closing the main window closes the tab windows too.

### Reconnecting

When the connection drops, the tab says so and offers **Reconnect**. Select **Reconnect**. Once the cluster is back, the tab attaches to the session again.

"This session has ended." means the session is gone, for example because its compute node's time ran out.

## The timeline

The map on the right edge of a terminal shows the whole session's output, with prompts, tables, and your marks. Scroll up or drag the map to read earlier output in a copy over the terminal. The session keeps running underneath.

- Select **Back to live**, press `Esc`, or start typing to return to the terminal.
- The arrows for **Prompts** step to the previous or next command you ran. Moving down past the last one returns you to live output.

### Marks

A mark is a named place in the history. Add one while you are reading earlier output.

1. Select the gutter to the left of a line, or press `M`.
2. Name the mark.

**Marks** lists your marks, with **Copy**, **Rename**, and **Remove**. Marks are kept in your home folder on the cluster, so every device sees them. A mark keeps its text after the session ends.

## Settings

In **Settings**, under **Terminals**, use **Select to copy** and the **Monitoring bar**. The **Monitoring bar** shows CPU, memory, and network under each terminal.

Under **Fonts** on the same page, pick the font for terminals and code from the fixed-width fonts on your computer, and a text size for terminals and one for code. The size of everything else (menus, lists, tabs, dialogs) is **Text size** under **General**.

## Reading back in a chat

Press **Esc** in the message box to stop the agent while it works. Press **Ctrl+F** (⌘F on a Mac) to find words in the chat. Find searches the messages read so far, and says so while
there are earlier ones: select **Read earlier ones** to search further back.

A Claude chat opens at its end, with your latest messages. Scroll to the top and the messages before them are read
in above, as far back as the conversation goes; a note at the top says when more is coming. While you read further
up, a button at the bottom takes you back to the end, and says when new messages came in the meantime.

## When Claude's sign-in expires

When Claude answers that its sign-in has expired, the **Chat** view says so above the message box. Select
**Sign in (/login)**: the terminal opens with Claude's sign-in. Come back to **Chat** when you're done. On the phone,
the note asks you to do this on your computer.

## Pasting an image

Agents such as Claude and Codex run on the cluster, so they can't see your computer's clipboard. When you paste an
image into a terminal, HPC Hub saves it on the cluster and types its path, and the agent attaches it.

1. Copy an image or take a screenshot.
2. In the terminal, press **Ctrl+V** or **Ctrl+Shift+V**, or right-click and select **Paste**.

In the **Chat** view, select the message box and press **Ctrl+V**: the images show small above your message, all of
them when you copied several. Add your question and send it. Images, files and text you didn't send yet stay with the
chat while you look at the terminal or another page.

The image is saved in `~/.hpc-hub/pastes` on the cluster, where only you can read it. Images older than 7 days are
deleted the next time you paste one. PNG, JPEG, GIF and WebP work, up to 20 MB.

## Pasting a PDF or another file into the chat

1. Copy one or more files in your computer's file manager.
2. In the **Chat** view, select the message box and press **Ctrl+V**. Each file shows above your message by its name.
   It shows how much has been uploaded. After that, click a file to see it.
3. Write what you want, and send it.

The files go to `tmp/pasted` in the chat's folder on the cluster, and the agent gets their paths. Git ignores that
folder, and HPC Hub never deletes it, so remove it when you no longer need the files. If HPC Hub can't write in the chat's
folder, they go to `~/.hpc-hub/pasted`. Each file can be up to 500 MB. To send a folder, upload it on the **Files**
page.

## Pasting scripts

When a script contains `set -e`, save it to a file and run it with bash. Pasting it ends the terminal's shell when a command fails.

1. Save the script to a file.
2. Run `bash setup.sh`.

See [Troubleshooting](troubleshooting.md#a-pasted-script-closed-my-terminal).
