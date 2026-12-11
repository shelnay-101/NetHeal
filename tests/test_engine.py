"""Report Table 3.9 test cases T1-T6 (+ extras) run against the simulator."""


def fails(env, status=None):
    rows = env.repo.recent_failures(100)
    return [f for f in rows if status is None or f["status"] == status]


def test_T1_normal_network(env):
    env.eng.run_cycle()
    assert all(d["status"] == "up" for d in env.repo.devices(monitored_only=True))
    assert fails(env) == []
    assert env.db.query("SELECT * FROM email_logs") == []
    assert len(env.db.query("SELECT * FROM monitoring_logs")) == 6


def test_T2_admin_down_is_healed_and_emailed(env):
    env.drv.inject("admin_down", "R1", "GigabitEthernet0/1")
    env.eng.run_cycle()
    (f,) = fails(env)
    assert f["failure_type"] == "ADMIN_DOWN" and f["status"] == "resolved" and f["resolved_at"]
    rec = env.repo.recent_recoveries()
    assert len(rec) == 1 and rec[0]["result"].startswith("success")
    assert "no shutdown" in rec[0]["recovery_action"]
    assert env.drv.if_state[("R1", "GigabitEthernet0/1")] == "up"
    kinds = sorted(e["email_type"] for e in env.repo.recent_emails())
    assert kinds == ["failure", "recovery_success"]


def test_T3_recovery_blocked_two_attempts_then_manual(env):
    env.drv.inject("admin_down", "R1", "GigabitEthernet0/1")
    env.drv.inject("block_recovery", "R1")
    env.eng.run_cycle()
    (f,) = fails(env)
    assert f["status"] == "manual_action_needed"
    assert len(env.repo.recent_recoveries()) == 2
    assert "recovery_failed" in {e["email_type"] for e in env.repo.recent_emails()}
    env.eng.run_cycle()                       # no endless retries
    assert len(env.repo.recent_recoveries()) == 2


def test_T4_link_down_alert_only(env):
    env.drv.inject("link_down", "R1", "GigabitEthernet0/1")
    env.eng.run_cycle()
    types = {f["failure_type"] for f in fails(env)}
    assert types == {"LINK_DOWN"}                       # both ends reported as separate events
    assert env.repo.recent_recoveries() == []
    assert env.drv.applied == {}                        # no command was ever sent


def test_T5_device_unreachable(env):
    env.drv.inject("device_down", "R2")
    env.eng.run_cycle()
    (f,) = fails(env)
    assert (f["failure_type"], f["hostname"], f["status"]) == ("DEVICE_UNREACHABLE", "R2", "open")
    assert env.repo.recent_recoveries() == [] and env.drv.applied == {}


def test_T6_one_email_while_failure_stays_open(env):
    env.drv.inject("device_down", "R2")
    for _ in range(4):
        env.eng.run_cycle()
    assert len(fails(env)) == 1
    assert len(env.repo.recent_emails()) == 1


def test_failure_clears_and_resolves(env):
    env.drv.inject("device_down", "R2")
    env.eng.run_cycle()
    env.drv.clear()
    env.eng.run_cycle()
    (f,) = fails(env)
    assert f["status"] == "resolved"
    assert {e["email_type"] for e in env.repo.recent_emails()} == {"failure", "resolved"}


def test_management_interface_never_healed(env):
    env.drv.inject("admin_down", "R1", "GigabitEthernet0/0")   # protected mgmt interface
    env.eng.run_cycle()
    (f,) = fails(env)
    assert f["status"] == "manual_action_needed"
    assert env.drv.applied == {}


def test_maintenance_interface_is_ignored(env):
    i = env.repo.interface(env.repo.device(hostname="R1")["device_id"], "GigabitEthernet0/2")
    env.repo.set_maintenance(i["interface_id"], True)
    env.drv.inject("admin_down", "R1", "GigabitEthernet0/2")
    env.eng.run_cycle()
    assert fails(env) == [] and env.drv.applied == {}


def test_ssh_failure_and_latency_rules(env):
    env.drv.inject("ssh_fail", "SW1")
    env.drv.inject("slow", "SW2")
    env.eng.run_cycle()
    assert {(f["hostname"], f["failure_type"]) for f in fails(env)} == {("SW1", "SSH_FAILURE"), ("SW2", "HIGH_LATENCY")}
