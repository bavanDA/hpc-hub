from hpc_hub.core import config


def test_defaults_per_cluster():
    by_id = {c.id: c for c in config.default_clusters()}
    assert by_id["wulver"].profile.cpus == 4
    assert by_id["yale"].profile.cpus == 2
    assert by_id["yale"].vpn.gateway == "access.yale.edu"
    assert not by_id["sdsc"].vpn.enabled


def test_round_trip(tmp_path):
    path = tmp_path / "clusters.toml"
    clusters = config.default_clusters()
    clusters[0].profile.cpus = 8
    clusters[0].profile.extra_args = 'say "hi"'
    clusters[1].vpn.enabled = False
    config.save(clusters, path)

    loaded = config.load(path)
    assert loaded[0].profile.cpus == 8
    assert loaded[0].profile.extra_args == 'say "hi"'
    assert loaded[1].vpn.enabled is False
    assert loaded[2].host == "login.expanse.sdsc.edu"


def test_unknown_keys_ignored(tmp_path):
    path = tmp_path / "clusters.toml"
    path.write_text('[clusters.wulver]\nbogus = 1\nport = "x"\n[clusters.nope]\nhost = "a"\n')
    loaded = config.load(path)
    assert loaded[0].port == 22
    assert len(loaded) == 4  # the built-in ones; nope isn't one


def test_load_strips_user_from_host(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[clusters.wulver]\nhost = "bd1@wulver.njit.edu"\n')
    assert config.load(path)[0].host == "wulver.njit.edu"


def test_reuse_running_job_roundtrip(tmp_path):
    clusters = config.default_clusters()
    clusters[0].reuse_running_job = True
    path = tmp_path / "c.toml"
    config.save(clusters, path)
    assert config.load(path)[0].reuse_running_job is True


def test_tool_settings_roundtrip(tmp_path):
    clusters = config.default_clusters()
    clusters[1].vscode.command = "vscode"
    clusters[1].claude.remote = True
    clusters[1].globus.collection_id = "abc"
    path = tmp_path / "c.toml"
    config.save(clusters, path)
    y = config.load(path)[1]
    assert (y.vscode.command, y.claude.remote, y.globus.collection_id) == ("vscode", True, "abc")


def test_app_settings(tmp_path):
    path = tmp_path / "app.toml"
    config.save_app(config.AppSettings(globus_client_id="cid"), path)
    assert config.load_app(path).globus_client_id == "cid"
    assert config.load_app(path).appearance == "system"
    config.save_app(config.AppSettings(appearance="light"), path)
    assert config.load_app(path).appearance == "light"
    path.write_text('[app]\nappearance = "purple"\n')  # hand-edited: back to following the computer
    assert config.load_app(path).appearance == "system"


def test_split_tunnel_defaults():
    by_id = {c.id: c for c in config.default_clusters()}
    assert by_id["wulver"].vpn.split_tunnel and by_id["wulver"].vpn.domains == "njit.edu"
    assert "128.36.0.0/16" in by_id["yale"].vpn.routes


def test_vscode_job_roundtrip(tmp_path):
    path = tmp_path / "c.toml"
    clusters = config.default_clusters()
    clusters[0].vscode.compute.gpus = 1
    clusters[0].vscode.compute.qos = "high"
    config.save(clusters, path)
    w = config.load(path)[0]
    assert (w.vscode.compute.gpus, w.vscode.compute.qos, w.vscode.compute.cpus) == (1, "high", 16)
    assert w.vscode.command.endswith(config.TUNNEL)


def test_empty_vscode_command_gets_default(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[clusters.yale.vscode]\ncommand = ""\n')
    assert config.load(path)[1].vscode.command == f"{config.TUNNEL} --name yale"


def test_a_saved_built_in_note_is_still_said_by_key(tmp_path):
    """Settings save every field, the key page's note too, as plain English; loaded again it is the built-in Text,
    so the app still shows it in its language. A note you changed stays yours."""
    path = tmp_path / "c.toml"
    config.save(config.default_clusters(), path)
    note = config.load(path)[1].key_page_note
    assert note == "That page only loads on campus or on the VPN." and note.key == "backend.clusters.keyPageCampus"
    path.write_text('[clusters.yale]\nkey_page_note = "Ask the help desk first."\n')
    assert config.load(path)[1].key_page_note == "Ask the help desk first."


def test_agent_compute_roundtrip(tmp_path):
    path = tmp_path / "c.toml"
    clusters = config.default_clusters()
    assert clusters[0].claude.compute.cpus == 0  # not picked yet: the cluster's node settings are used
    clusters[0].claude.compute = config.ComputeProfile(cpus=8, mem_gb=32, time="02:00:00", gpus=1)
    config.save(clusters, path)
    c = config.load(path)[0].claude.compute
    assert (c.cpus, c.mem_gb, c.time, c.gpus) == (8, 32, "02:00:00", 1)



def test_short_names(tmp_path):
    by_id = {c.id: c.short_name for c in config.default_clusters()}
    assert by_id == {"wulver": "Wulver", "yale": "Yale", "sdsc": "SDSC", "delta": "Delta"}
    assert config.ClusterConfig(id="x", name="Great Lakes (UMich)").short_name == "Great Lakes"
    path = tmp_path / "old.toml"  # saved before there was a short field
    path.write_text('[clusters.yale]\nname = "Yale Bouchet"\nhost = "bouchet.ycrc.yale.edu"\n')
    assert config.load(path)[1].short_name == "Yale"


def test_old_chrome_profile_sign_in_falls_back_to_the_app_window(tmp_path):
    path = tmp_path / "clusters.toml"
    path.write_text('[clusters.wulver.vpn]\nbrowser = "Uni"\n[clusters.yale.vpn]\nbrowser = "hpc-hub:chrome-window"\n')
    loaded = {c.id: c for c in config.load(path)}
    assert loaded["wulver"].vpn.browser == "" and loaded["yale"].vpn.browser == config.CHROME_WINDOW


def test_how_each_cluster_logs_in_is_said(tmp_path):
    path = tmp_path / "clusters.toml"
    path.write_text('[clusters.wulver]\nhost = "wulver.njit.edu"\n')  # saved before these settings existed
    by_id = {c.id: c for c in config.load(path)}
    wulver, yale = by_id["wulver"], by_id["yale"]
    assert wulver.password_only and not wulver.key_page
    assert wulver.username_label == "UCID" and yale.username_label == "NetID"
    assert yale.key_page.startswith("https://") and not yale.password_only
    assert yale.who == "Yale" and yale.key_help.startswith("https://docs.ycrc.yale.edu/")
    assert not yale.password_too and yale.vpn.enabled


def test_a_saved_billing_scale_never_hides_the_clusters_own(tmp_path):
    # 2026-12-01: Delta's settings saved before its scale was known kept billing_per_su = 1, so the fix didn't show
    path = tmp_path / "clusters.toml"
    clusters = config.default_clusters()
    for c in clusters:
        c.billing_per_su = 1
    config.save(clusters, path)
    loaded = {c.id: c.billing_per_su for c in config.load(path)}
    assert loaded["delta"] == 1000 and loaded["sdsc"] == 3600 and loaded["wulver"] == 1


# -- servers you added (Add a server) -------------------------------------------------------------------------------

def _server(cid="srv-lab-server", name="Lab server"):
    s = config.new_server(cid, name)
    s.host, s.port, s.ssh_key, s.slurm = "lab.example.edu", 2222, "/home/jdoe/.ssh/hpchub_ed25519", False
    s.machine = config.Machine(os="Ubuntu 24.04", cores=32, mem_gb=125, gpus=["A100", "A100"], hostname="n0042")
    return s


def test_a_server_round_trips_with_its_machine(tmp_path):
    path = tmp_path / "clusters.toml"
    config.save([*config.default_clusters(), _server()], path)
    loaded = config.load(path)
    assert [c.id for c in loaded][-1] == "srv-lab-server" and len(loaded) == 5
    s = loaded[-1]
    assert (s.kind, s.name, s.host, s.port, s.slurm, s.is_server) == ("server", "Lab server", "lab.example.edu",
                                                                       2222, False, True)
    assert s.machine == config.Machine(os="Ubuntu 24.04", cores=32, mem_gb=125, gpus=["A100", "A100"],
                                       hostname="n0042")
    assert not s.vpn.enabled and not s.request_node_on_connect and s.ssh_key.endswith("hpchub_ed25519")
    assert all(c.kind == "cluster" and not c.is_server for c in loaded[:4])


def test_a_table_without_kind_or_with_an_odd_id_is_still_left_out(tmp_path):
    path = tmp_path / "clusters.toml"
    path.write_text('[clusters.nope]\nname = "Nope"\nhost = "a"\n'
                    '[clusters."srv-../x"]\nkind = "server"\nname = "Bad"\n'
                    '[clusters.srv-noname]\nkind = "server"\n'
                    '[clusters.wulver]\nkind = "server"\n')  # a built-in cluster is never a server
    loaded = config.load(path)
    assert [c.id for c in loaded] == ["wulver", "yale", "sdsc", "delta"]
    assert loaded[0].kind == "cluster" and loaded[0].vpn.enabled


def test_a_servers_table_cant_turn_on_a_vpn_or_a_password(tmp_path):
    path = tmp_path / "clusters.toml"
    path.write_text('[clusters.srv-lab]\nkind = "server"\nname = "Lab"\nhost = "jdoe@lab.example.edu"\n'
                    'password_only = true\nsecond_factor = "code"\nkey_page = "https://x.example.edu"\n'
                    '[clusters.srv-lab.vpn]\nenabled = true\ngateway = "vpn.example.edu"\n')
    s = config.load(path)[-1]
    assert (s.host, s.password_only, s.second_factor, s.key_page, s.vpn.enabled) == (
        "lab.example.edu", False, "duo", "", False)


def test_save_chosen_keeps_a_new_server_and_remove_takes_it_away(tmp_path):
    path = tmp_path / "clusters.toml"
    config.save(config.default_clusters(), path)
    shown = [c for c in config.load(path) if c.id == "wulver"] + [_server()]
    config.save_chosen(shown, path)
    assert [c.id for c in config.load(path)][-1] == "srv-lab-server"
    config.save_chosen([c for c in config.load(path) if c.id == "wulver"], path)  # not shown: still saved
    assert "srv-lab-server" in [c.id for c in config.load(path)]
    config.remove("wulver", path)  # a built-in cluster stays
    config.remove("srv-lab-server", path)
    assert [c.id for c in config.load(path)] == ["wulver", "yale", "sdsc", "delta"]


def test_server_ids_are_slugs_that_never_repeat():
    assert config.server_id("Lab server", set()) == "srv-lab-server"
    assert config.server_id("Lab server", {"srv-lab-server"}) == "srv-lab-server-2"
    assert config.server_id("Lab server!", {"srv-lab-server", "srv-lab-server-2"}) == "srv-lab-server-3"
    assert config.server_id("  ../Ünï  GPU  ", set()) == "srv-n-gpu"
    assert config.server_id("!!!", set()) == "srv-server"
    assert all(config.SERVER_ID.fullmatch(config.server_id(n, set())) for n in ("a", "A--b", "x" * 99, "Lab 2"))
