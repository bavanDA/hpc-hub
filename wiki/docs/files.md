# Files and transfers

Browse your folders on each cluster, preview and edit files, upload and download, and copy files between clusters.

## Browse a cluster

The **Browse** tab in **Files** shows one cluster at a time. Your places are on the left, and the path is at the top.

Select a file to preview it. PDFs, images, and text show next to the list. In a PDF you can search, zoom, look up words, and read aloud.

Right-click a file or folder for **Open**, **Edit in Code**, **Download**, **Rename**, **Copy path**, **Make a zip**, **Extract here**, or **Delete**.

!!! warning

    **Delete** asks you to confirm first. Deleting is permanent: there is no trash.

## Upload and download

Right-click empty space in the folder for **Upload files here** and **New folder**.

Select **Download** on a file or folder to save it on your computer.

## Copy files between clusters

Copy a file or folder from one cluster to a folder on another. Both clusters have to be connected.

!!! note

    Two clusters with a VPN each can be connected at the same time, each through its own VPN. See [First sign-in](first-sign-in.md#connect).

1. Select **Copy, then paste on any cluster** on the file or folder.
2. Go to the folder on the other cluster and select **Paste here**.
3. Select **How**:
    - **Through this laptop**: keep HPC Hub open and keep the computer awake until the copy finishes.
    - **Globus**: the clusters copy the files to each other. The transfer keeps going after you close HPC Hub. If Globus is not set up yet, follow [Set up Globus](#set-up-globus) first.

## When a name is already there

HPC Hub never replaces your files without asking. When an upload, a paste, a copy, **Extract here**, or a project copy meets a name that is already there, it asks:

- **Replace** writes over the file there. For a folder, files with the same names are replaced and its other files stay.
- **Keep both** gives yours a new name, such as `results (1).csv`.
- **Leave it out** keeps only the file there. For a folder, **Add what is missing** copies the files it does not have yet and changes none.

Tick **Do the same for** the rest to answer once. **Cancel** copies nothing.

A copy pasted into its own folder always becomes a second one. **Make a zip** always makes a new archive: when the name is taken, it is called `results (1).zip`.

Saving a file in **Code** keeps who can open it: its owner, group, permissions, and access list stay the same.

## Links in a folder

A link (symlink) is a small file that points to another file or folder.

- **You copy a link itself**: you get what it points to, under the link's name. A link that points to nothing is not copied, and HPC Hub says so.
- **Links inside a folder you copy to a cluster**: they stay links. A link to another place in the same folder works in the copy too. When a link leads outside the folder to something the copy does not have, the transfer says which one.
- **Links inside a folder you upload or download**: HPC Hub follows them and copies what they point to. It leaves out links that point to nothing and links back to a folder they are in, and says which.

A download that is not finished has a name that ends in `.part`. **Cancel** takes away what the download made and leaves your own files alone. If HPC Hub is closed or stopped by force in the middle, the `.part` file stays, even when the rest of a single file still came over. You can delete it: the next download starts again.

When you download many files at once, a few run at a time and the others wait.

When something in a download cannot be read, the rest is still copied, and the transfer ends with an error that names what is missing.

**Globus** leaves links out. When HPC Hub is connected to the cluster the folder comes from, it says which.

## Follow a transfer

The **Transfers** tab lists copies through this laptop and Globus transfers. It shows progress for each one. You can select **Cancel transfer** or **Open in Globus**.

## Set up Globus

A Globus transfer copies files from one cluster to another and keeps going after you close HPC Hub. You set this up once.

1. At app.globus.org, open Settings, then Developers, and register a free app for native applications distributed to users.
2. Name the app HPC Hub and add the redirect `https://auth.globus.org/v2/web/auth-code`.
3. Copy the Client ID. Under **Set up Globus**, paste it and select **Save**.
4. Sign in to Globus in your browser with your organization's login. If Globus shows a code, paste it into HPC Hub.
5. HPC Hub finds each cluster's Globus collection. If it cannot, pick the collection from the list.
6. When a collection needs your consent, select **Allow**.

On some clusters the collection only works while Globus Connect runs there. HPC Hub tells you, and offers to start it on the login node. It shares your folders only with your own Globus account: home can be copied from but not written to (its hidden files and folders, such as `.ssh`, not at all), and your project and scratch folders are read-write. Copy into a project or scratch folder. If Globus Connect is already running there because you started it yourself, or an older version of it is running, starting it from HPC Hub stops that one and runs it again with these rules. That applies even if you started it yourself with other settings.
