"""NetQoS-Campus live Network Operations Center dashboard (Streamlit)."""

import os
from datetime import datetime

import pandas as pd
import plotly.express as px
import requests
import streamlit as st

API_URL = os.getenv("NETQOS_API_URL", "http://127.0.0.1:8000").rstrip("/")

DEPARTMENTS = {
    "CSE": {"vlan": 10, "subnet": "192.168.10.0/24"},
    "AI": {"vlan": 20, "subnet": "192.168.20.0/24"},
    "ECE": {"vlan": 30, "subnet": "192.168.30.0/24"},
}
DEPT_COLORS = {"CSE": "#2a78d6", "AI": "#1baa7a", "ECE": "#e8862c"}
PROTOCOL_COLORS = {
    "HTTPS": "#2a78d6", "HTTP": "#e8862c", "DNS": "#1baa7a",
    "SSH": "#8b5cd6", "OTHER": "#8a8f98",
}
BUCKET = "4s"  # two agent intervals, so normal jitter does not leave holes in the lines

st.set_page_config(page_title="NetQoS-Campus NOC", page_icon="📡", layout="wide")


def api_get(path: str, **params):
    response = requests.get(f"{API_URL}{path}", params=params, timeout=5)
    response.raise_for_status()
    return response.json()


def local_time(values: pd.Series) -> pd.Series:
    """Convert UTC ISO strings to the dashboard host's local time."""
    zone = datetime.now().astimezone().tzinfo
    return pd.to_datetime(values, utc=True, format="ISO8601").dt.tz_convert(zone).dt.tz_localize(None)


def chart_layout(figure, height=360):
    figure.update_layout(height=height, margin=dict(l=10, r=10, t=10, b=10),
                         legend_title_text="", uirevision="keep")
    return figure


def department_card(dept: str, devices: list):
    info = DEPARTMENTS[dept]
    members = [d for d in devices if d["department"] == dept]
    with st.container(border=True):
        st.subheader(f"{dept} Department")
        st.caption(f"VLAN {info['vlan']} | {info['subnet']}")
        if not members:
            st.markdown(":gray-background[**WAITING**]")
            st.text("No agent has reported yet.")
            return
        # Prefer an online device; among equals, the most recently seen.
        members.sort(key=lambda d: (d["status"] != "ONLINE", d["seconds_since_seen"]))
        device = members[0]
        online = device["status"] == "ONLINE"
        badge = ":green-background[**● ONLINE**]" if online else ":red-background[**● OFFLINE**]"
        st.markdown(badge)
        st.text(f"Host: {device['device_name']}\nIP:   {device['ip_address']}")
        left, right = st.columns(2)
        left.metric("Download (Kbps)", f"{device['download_kbps'] if online else 0:,.0f}")
        right.metric("Upload (Kbps)", f"{device['upload_kbps'] if online else 0:,.0f}")
        total = sum(d["total_sent_mb"] + d["total_recv_mb"] for d in members)
        st.metric("Total Data Consumed (MB)", f"{total:,.2f}")
        if len(members) > 1:
            others = ", ".join(f"{d['device_name']} ({d['status']})" for d in members[1:])
            st.caption(f"Also in this department: {others}")


def throughput_chart(records: list):
    st.subheader("Live Throughput by Department (last 15 minutes)")
    if not records:
        st.info("No telemetry yet. Start an agent to see live traffic.")
        return
    frame = pd.DataFrame(records)
    frame["time"] = local_time(frame["timestamp"]).dt.floor(BUCKET)
    frame["kbps"] = frame["upload_kbps"] + frame["download_kbps"]
    # Average each device within a bucket, then add devices of the same department.
    per_device = frame.groupby(["time", "department", "device_name"], as_index=False)["kbps"].mean()
    table = per_device.pivot_table(index="time", columns="department", values="kbps", aggfunc="sum")
    # Reindex over the full range so offline periods show as gaps, not straight lines.
    table = table.reindex(pd.date_range(table.index.min(), table.index.max(), freq=BUCKET, name="time"))
    long = table.reset_index().melt(id_vars="time", var_name="department", value_name="kbps")
    figure = px.line(long, x="time", y="kbps", color="department",
                     color_discrete_map=DEPT_COLORS,
                     category_orders={"department": list(DEPARTMENTS)},
                     labels={"time": "Time", "kbps": "Throughput (Kbps)"})
    figure.add_hline(y=5000, line_dash="dash", line_color="#d64545",
                     annotation_text="QoS threshold per device: 5000 Kbps")
    figure.update_layout(hovermode="x unified")
    st.plotly_chart(chart_layout(figure, 380), key="throughput")


def consumption_chart(summary: list):
    st.subheader("Data Consumption by Department")
    frame = pd.DataFrame(summary).rename(
        columns={"total_sent_mb": "Upload MB", "total_recv_mb": "Download MB"})
    long = frame.melt(id_vars="department", value_vars=["Upload MB", "Download MB"],
                      var_name="direction", value_name="mb")
    figure = px.bar(long, x="department", y="mb", color="direction", barmode="group",
                    color_discrete_map={"Upload MB": "#8b5cd6", "Download MB": "#2a78d6"},
                    labels={"department": "Department", "mb": "Data (MB)"})
    st.plotly_chart(chart_layout(figure), key="consumption")


def protocol_chart(devices: list):
    st.subheader("Live Protocol Distribution")
    counts = {name: 0 for name in PROTOCOL_COLORS}
    for device in devices:
        if device["status"] == "ONLINE":
            for name, value in device["protocols"].items():
                counts[name] = counts.get(name, 0) + value
    if not sum(counts.values()):
        st.info("No active connections reported by online devices.")
        return
    frame = pd.DataFrame({"protocol": list(counts), "connections": list(counts.values())})
    figure = px.pie(frame, names="protocol", values="connections", hole=0.55, color="protocol",
                    color_discrete_map=PROTOCOL_COLORS,
                    category_orders={"protocol": list(PROTOCOL_COLORS)})
    figure.update_traces(textinfo="percent", textposition="inside", sort=False)
    st.plotly_chart(chart_layout(figure), key="protocols")


def alert_feed(alerts: list):
    st.subheader("Automated QoS Alerts")
    if not alerts:
        st.success("No QoS violations recorded.")
        return
    with st.container(height=320):
        times = local_time(pd.Series([a["timestamp"] for a in alerts])).dt.strftime("%H:%M:%S")
        for when, alert in zip(times, alerts):
            st.warning(f"**{when} · {alert['severity']} · {alert['alert_type']}**  \n"
                       f"{escape_markdown(alert['message'])}")


def escape_markdown(text: str) -> str:
    """Device names arrive over the network, so never let them act as markdown."""
    for char in "\\`*_[]<>$:":
        text = text.replace(char, "\\" + char)
    return text


def telemetry_table(records: list):
    with st.expander("Raw Telemetry Log (newest 200 samples)"):
        if not records:
            st.write("Nothing recorded yet.")
            return
        frame = pd.DataFrame(records[-200:][::-1])
        frame["time"] = local_time(frame["timestamp"]).dt.strftime("%Y-%m-%d %H:%M:%S")
        frame["protocols"] = frame["protocols"].apply(
            lambda p: ", ".join(f"{k}:{v}" for k, v in p.items()))
        columns = ["time", "device_name", "department", "vlan_id", "subnet", "ip_address",
                   "download_kbps", "upload_kbps", "total_recv_mb", "total_sent_mb",
                   "packet_count", "protocols"]
        st.dataframe(frame[columns], hide_index=True)


def topology_reference():
    with st.expander("Simulated Campus Topology Reference (VLANs & ACL Policy)"):
        segments = [(info["vlan"], dept, info["subnet"]) for dept, info in DEPARTMENTS.items()]
        segments.append((40, "Servers", "192.168.40.0/24"))
        st.table(pd.DataFrame(
            [{"VLAN": vlan, "Segment": name, "Subnet": subnet,
              "Gateway": subnet.replace(".0/24", ".1")} for vlan, name, subnet in segments]
        ).set_index("VLAN"))
        st.markdown(
            "- **Inter-VLAN routing:** Router-on-a-Stick on `Campus-Gateway`\n"
            "- **Campus-Server (VLAN 40):** static `192.168.40.2/24`, gateway `192.168.40.1`; "
            "centralized DHCP, internal DNS and HTTP portal\n"
            "- **DHCP relay:** `ip helper-address 192.168.40.2` on `Gig0/0.10`, `Gig0/0.20` "
            "and `Gig0/0.30`\n"
            "- **Internal DNS:** A record `netqos.campus.edu` → `192.168.40.2`")
        st.markdown("**Extended ACL `ECE_POLICY`**, applied inbound on `Campus-Gateway` "
                    "sub-interface `Gig0/0.30` (`ip access-group ECE_POLICY in`)")
        st.table(pd.DataFrame([
            {"Order": 1, "Rule": "deny ip 192.168.30.0 0.0.0.255 192.168.20.0 0.0.0.255",
             "Effect": "Blocks ECE (VLAN 30) from reaching AI (VLAN 20)"},
            {"Order": 2, "Rule": "permit ip 192.168.30.0 0.0.0.255 any",
             "Effect": "Permits ECE to reach Campus-Server (VLAN 40) and other permitted networks"},
        ]).set_index("Order"))
        st.caption("This is a simulated design, stored in NetQoS-Campus_cisco.pkt in the "
                   "repository root. It is a static reference, not live router state.")


@st.fragment(run_every=2)
def live_view():
    try:
        latest = api_get("/api/metrics/latest")
        history = api_get("/api/metrics/history", minutes=15)["records"]
        summary = api_get("/api/metrics/summary")["departments"]
        alerts = api_get("/api/alerts")["alerts"]
    except requests.RequestException as error:
        st.error(f"Cannot reach the collector at {API_URL}. Retrying every 2 seconds.")
        st.caption(type(error).__name__)
        return

    devices = latest["devices"]
    st.metric("Online Devices", f"{latest['online_count']} / {latest['total_count']}")
    for column, dept in zip(st.columns(3), DEPARTMENTS):
        with column:
            department_card(dept, devices)

    throughput_chart(history)

    left, right = st.columns(2)
    with left:
        consumption_chart(summary)
    with right:
        protocol_chart(devices)

    alert_feed(alerts)
    telemetry_table(history)


st.title("NetQoS-Campus — Real-Time Campus Network Operations Center")

with st.sidebar:
    st.header("Controls")
    st.caption(f"Collector API: {API_URL}")
    if st.button("Reset Demo Data", type="primary"):
        try:
            requests.post(f"{API_URL}/api/reset", timeout=5).raise_for_status()
            st.success("Demo data cleared.")
        except requests.RequestException:
            st.error("Reset failed: the collector is unreachable.")
    st.markdown("**QoS rule:** download + upload above 5000 Kbps raises a "
                "`BANDWIDTH_SPIKE` warning (30 s cooldown per device).")

live_view()
topology_reference()
