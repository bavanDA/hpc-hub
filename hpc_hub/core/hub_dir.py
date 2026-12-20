"""~/.hpc-hub on the cluster: job logs (a VS Code job's device code among them), a desktop's password, pasted
images, terminals' state, agents' prompts. Whichever feature writes there first makes it private, and each one closes
it again if it was made open before (a plain mkdir -p makes it 755 with the usual umask 022)."""

# One shell step for the cluster, before anything is written under ~/.hpc-hub
PRIVATE = 'mkdir -p -m 700 "$HOME/.hpc-hub" && chmod 700 "$HOME/.hpc-hub"'
