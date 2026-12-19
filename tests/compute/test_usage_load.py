import pytest

from hpc_hub.compute.usage import load


def test_load():
    text = ("@PART\ngeneral*|up|97|11682/734/0/12416\ngpu|up|28|1373/1955/256/3584\n"
            "@GPU\ngpu|gpu:a100_40g:4,gpu:a100_10g:8|gpu:a100_40g:1(IDX:0),gpu:a100_10g:0(IDX:N/A)|\n"
            "general|(null)|(null)|\n@PEND\n    102 general\n@RUN\n    211 general\n     79 gpu\n")
    g, gpu = load.parse_load(text)
    assert (g.name, g.cpus_used, g.cpus_total) == ("general", 11682, 12416)
    assert (g.pending, g.running, g.gpus_total) == (102, 211, 0)
    assert (gpu.gpus_used, gpu.gpus_total, gpu.pending) == (1, 12, 0)


def test_script_is_valid_bash():
    import subprocess
    assert subprocess.run(["bash", "-n", "-c", load.LOAD]).returncode == 0


def gres_text(entries) -> str:
    return ",".join((f"gpu:{t}:{n}" if t else f"gpu:{n}") + s for t, n, s in entries) or "(null)"


def gres_entries(rng):
    return [(rng.choice(["", "a100", "a100_10g", "v100", "h100", "l40s", "rtx_5000_ada"]), rng.randint(0, 16),
             rng.choice(["", "(S:0-1)", "(IDX:0-3)", "(IDX:N/A)", "(IDX:0,2-3)"])) for _ in range(rng.randint(0, 3))]


UNTYPED = pytest.mark.xfail(strict=True, reason="PB-07: load._gpus counts only gpu:<type>:<n>, so the untyped 'gpu:4' "
                            "(Expanse) counts 0 GPUs on the Usage page")


@UNTYPED
def test_load_counts_every_gpu_typed_or_not():
    """Partition.gpus_total is the GPUs in the partition; the rest of the app reads 'gpu:4' as 4 (gpus.GRES)."""
    import random
    rng = random.Random(707)
    for _ in range(500):
        nodes = [(gres_entries(rng), gres_entries(rng)) for _ in range(rng.randint(1, 4))]
        text = "@PART\ngpu|up|4|10/20/0/30\n@GPU\n" + "".join(
            f"gpu|{gres_text(total)}|{gres_text(used)}|\n" for total, used in nodes) + "@PEND\n@RUN\n"
        (p,) = load.parse_load(text)
        want = (sum(n for total, _ in nodes for _, n, _ in total), sum(n for _, used in nodes for _, n, _ in used))
        assert (p.gpus_total, p.gpus_used) == want, (text, p)


@UNTYPED
def test_load_and_the_job_form_agree_on_a_gres_entrys_count():
    from hpc_hub.compute import gpus
    for t in ("", "a100", "a100_10g", "rtx_5000_ada"):
        for n in (1, 4, 16):
            for s in ("", "(S:0-1)", "(IDX:0-3)"):
                text = gres_text([(t, n, s)])
                m = gpus.GRES.match(text.split("(")[0])
                assert m and int(m.group(2)) == load._gpus(text), text
