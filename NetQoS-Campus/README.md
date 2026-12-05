# NetQoS-Campus

Real-Time Campus Network Monitoring, Traffic Analysis and Automated Management Framework.

Department laptops run a lightweight **agent** that reports throughput and connection
statistics every 2 seconds. A **collector** (FastAPI + SQLite) stores them and applies QoS
rules, and a **dashboard** (Streamlit + Plotly) shows the campus live.

```
 CSE laptop (VLAN 10) --\
 AI  laptop (VLAN 20) ----> collector :8000 --> SQLite (data/netqos.db)
 ECE laptop (VLAN 30) --/          |
                                   +--> dashboard :8501
```

| Department | VLAN | Subnet            |
|------------|------|-------------------|
| CSE        | 10   | 192.168.10.0/24   |
| AI         | 20   | 192.168.20.0/24   |
| ECE        | 30   | 192.168.30.0/24   |

## Project structure

```
NetQoS-Campus/
├── server/
│   ├── collector.py          # FastAPI backend, SQLite database, QoS threshold engine
│   ├── dashboard.py          # Streamlit monitoring and comparison dashboard
│   ├── requirements.txt
│   └── Dockerfile
├── agent/
│   ├── agent.py              # Windows telemetry and connection protocol analyzer
│   └── requirements.txt
├── NetQoS-Campus_cisco.pkt   # Cisco Packet Tracer campus topology (Objective A)
├── docker-compose.yml
├── simulate_campus.ps1       # One-command local simulation
└── README.md
```

A `data/` folder (database and logs) is created when the project first runs.

## Campus Packet Tracer Architecture (Objective A)

[`NetQoS-Campus_cisco.pkt`](NetQoS-Campus_cisco.pkt) holds the simulated campus network.
Open it in Cisco Packet Tracer.

### VLAN and subnet plan

| VLAN | Segment | Subnet            | Gateway (on `Campus-Gateway`) |
|------|---------|-------------------|-------------------------------|
| 10   | CSE     | `192.168.10.0/24` | `192.168.10.1`                |
| 20   | AI      | `192.168.20.0/24` | `192.168.20.1`                |
| 30   | ECE     | `192.168.30.0/24` | `192.168.30.1`                |
| 40   | Servers | `192.168.40.0/24` | `192.168.40.1`                |

Each VLAN is its own broadcast domain, so departments are separated at Layer 2 and can only
reach each other through the router.

### Campus-Server (VLAN 40)

| Setting         | Value                                                  |
|-----------------|--------------------------------------------------------|
| Static IP       | `192.168.40.2/24`                                      |
| Default gateway | `192.168.40.1`                                         |
| Services        | Centralized DHCP, internal DNS, HTTP portal            |
| DNS A record    | `netqos.campus.edu` -> `192.168.40.2`                  |

### Router-on-a-Stick (`Campus-Gateway`)

`Campus-Gateway` routes between all four VLANs over one physical link to the switching
layer. The link is an 802.1Q trunk, and the router has one subinterface per VLAN, each
acting as that subnet's default gateway.

### DHCP relay (`ip helper-address`)

DHCP discovery is a broadcast, which a router does not forward. The client VLAN
subinterfaces relay those requests as unicast to the DHCP service on Campus-Server, so one
central server leases addresses to all three departments.

| Subinterface | VLAN     | Relay command                    |
|--------------|----------|----------------------------------|
| `Gig0/0.10`  | 10 (CSE) | `ip helper-address 192.168.40.2` |
| `Gig0/0.20`  | 20 (AI)  | `ip helper-address 192.168.40.2` |
| `Gig0/0.30`  | 30 (ECE) | `ip helper-address 192.168.40.2` |

### Internal DNS and HTTP portal (`netqos.campus.edu`)

Campus-Server holds the DNS A record `netqos.campus.edu` -> `192.168.40.2` and serves the
HTTP portal at that address, so campus hosts can open it by name. The name exists only
inside the Packet Tracer simulation; it does not resolve on your real Wi-Fi.

### Extended ACL (`ECE_POLICY`)

`ECE_POLICY` is applied **inbound** on `Campus-Gateway` subinterface `Gig0/0.30`, filtering
traffic as it enters the router from ECE:

```
ip access-list extended ECE_POLICY
 deny   ip 192.168.30.0 0.0.0.255 192.168.20.0 0.0.0.255
 permit ip 192.168.30.0 0.0.0.255 any
!
interface GigabitEthernet0/0.30
 ip access-group ECE_POLICY in
```

| Order | Action | Source               | Destination          | Effect                                                    |
|-------|--------|----------------------|----------------------|-----------------------------------------------------------|
| 1     | deny   | ECE `192.168.30.0/24` | AI `192.168.20.0/24` | ECE cannot reach AI                                       |
| 2     | permit | ECE `192.168.30.0/24` | any                  | ECE can reach Campus-Server and other permitted networks |

Entries are checked top down and the first match wins, so the deny must come before the
permit. Every extended ACL also ends with an implicit `deny ip any any`.

To verify the policy:

| Test                                      | Expected result |
|-------------------------------------------|-----------------|
| Ping from an ECE PC to an AI PC           | Fails           |
| Ping from an ECE PC to `192.168.40.2`     | Succeeds        |
| Open `netqos.campus.edu` from an ECE PC   | Portal loads    |
| `show access-lists ECE_POLICY` on router  | Match counters increase |

Because pings need a reply, an AI PC pinging an ECE PC also fails: the ECE reply is dropped
by the first entry.

### Relationship to the live monitor

The Packet Tracer file and the Python application are separate. The agents label
themselves with the same VLAN IDs and subnets for CSE, AI and ECE, but they do not read
from or configure the simulated network. VLAN 40 (Servers) has no agent.

## Requirements

- Windows 11
- Python 3.10 or newer (tick "Add python.exe to PATH" when installing)
- Docker Desktop (only for Docker mode)

All commands below are run in PowerShell from the `NetQoS-Campus` folder.

## A. Solo simulation (one laptop)

```powershell
pip install -r server\requirements.txt -r agent\requirements.txt
powershell -ExecutionPolicy Bypass -File .\simulate_campus.ps1
```

This starts the collector, the dashboard and three simulated department agents, then opens
<http://127.0.0.1:8501>. Press `Ctrl+C` to stop everything. Logs are in `data\logs`.

## B. Docker host mode

Start Docker Desktop, then:

```powershell
docker compose up -d --build
docker compose ps          # wait for "healthy"
docker compose logs -f     # optional
docker compose down        # stop (data is kept in .\data)
```

Dashboard: <http://localhost:8501>. API docs: <http://localhost:8000/docs>.

The container runs only the server. To feed it from the same laptop:

```powershell
python agent\agent.py --device CSE-Laptop --dept CSE --simulate
```

Open one terminal per department (`--dept AI --device AI-Laptop`, and so on).

## C. Four-laptop Wi-Fi demo

One laptop is the **host** (server and dashboard). Three friends run the **agent**.
All four must be on the same Wi-Fi network.

### Host laptop

1. Start the server, either with Docker:

   ```powershell
   docker compose up -d --build
   ```

   or without Docker, in two terminals:

   ```powershell
   python server\collector.py --host 0.0.0.0 --port 8000
   ```

   ```powershell
   python -m streamlit run server\dashboard.py --server.port 8501 --server.address 0.0.0.0
   ```

   (`simulate_campus.ps1` listens on 127.0.0.1 only, so do not use it for this demo.)

2. Find the host's Wi-Fi IPv4 address:

   ```powershell
   (Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias "Wi-Fi").IPAddress
   ```

3. Allow incoming connections. Run once in an **Administrator** PowerShell:

   ```powershell
   New-NetFirewallRule -DisplayName "NetQoS-Campus" -Direction Inbound -Protocol TCP -LocalPort 8000,8501 -Action Allow -Profile Any -RemoteAddress LocalSubnet
   ```

   After the demo: `Remove-NetFirewallRule -DisplayName "NetQoS-Campus"`

### Each friend's laptop

Copy the `agent` folder to the laptop, open PowerShell inside it, and replace
`192.168.1.50` with the host's IP.

```powershell
pip install -r requirements.txt
Test-NetConnection 192.168.1.50 -Port 8000      # TcpTestSucceeded should be True
```

Then run **one** of these, according to the laptop's department:

```powershell
python agent.py --host 192.168.1.50 --device CSE-Laptop --dept CSE --vlan 10 --subnet 192.168.10.0/24
python agent.py --host 192.168.1.50 --device AI-Laptop  --dept AI  --vlan 20 --subnet 192.168.20.0/24
python agent.py --host 192.168.1.50 --device ECE-Laptop --dept ECE --vlan 30 --subnet 192.168.30.0/24
```

Without `--simulate` the agent reports the laptop's real traffic. To trigger a QoS alert,
run a speed test or a large download (anything above 5 Mbps).

Anyone on the network can view the dashboard at `http://<host-ip>:8501`.

## QoS rule

If `download + upload > 5000 Kbps`, a `BANDWIDTH_SPIKE` warning is recorded, at most once
every 30 seconds per device. A device is `OFFLINE` after 10 seconds without telemetry.

## API

| Method | Path                               | Purpose                               |
|--------|------------------------------------|---------------------------------------|
| POST   | `/api/telemetry`                   | Agent upload, runs QoS checks         |
| GET    | `/api/metrics/latest`              | Latest state and status per device    |
| GET    | `/api/metrics/history?minutes=15`  | Time series                           |
| GET    | `/api/metrics/summary`             | Totals and averages per department    |
| GET    | `/api/alerts`                      | 20 newest alerts                      |
| GET    | `/api/health`                      | Health check                          |
| POST   | `/api/reset`                       | Clear all demo data                   |

## Agent options

| Flag          | Default          | Meaning                                    |
|---------------|------------------|--------------------------------------------|
| `--host`      | `127.0.0.1`      | Collector address                          |
| `--port`      | `8000`           | Collector port                             |
| `--device`    | `<dept>-Laptop`  | Unique device name                         |
| `--dept`      | `CSE`            | `CSE`, `AI` or `ECE`                       |
| `--vlan`      | by department    | `10`, `20` or `30`                         |
| `--subnet`    | by department    | Subnet label                               |
| `--simulate`  | off              | Synthetic traffic with the real machine IP |
| `--interval`  | `2`              | Seconds between samples                    |

## What the numbers mean (and their limits)

- **VLANs and subnets are logical labels.** Home Wi-Fi does not create real VLANs; each
  agent declares its department. The IP address shown is the laptop's real one.
- **Totals** are megabytes (1 MB = 1,000,000 bytes) since the agent started or since the
  last dashboard reset.
- **Real-mode throughput** covers all non-loopback interfaces, including local network
  traffic, not just internet traffic. A VPN adapter can cause traffic to be counted twice.
- **Protocol distribution** counts active connections by remote port, not bytes. Windows
  does not expose the remote address of UDP sockets this way, so most DNS lookups and
  HTTP/3 (QUIC) traffic do not appear.
- **Security:** the API and dashboard have no authentication, and anyone who can reach them
  can send data or reset it. Use them on a trusted network only; do not expose them to the
  internet.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Friend sees "send failed" | Check the host IP and firewall rule. Many college and public Wi-Fi networks block laptop-to-laptop traffic (client isolation); use a phone hotspot instead. |
| "Port 8000 is already in use" | `docker compose down`, or close the other collector. |
| `python` not found | Reinstall Python with "Add to PATH", or use `py` instead. |
| Device stays OFFLINE | Make sure the agent window is still running and each laptop uses a unique `--device`. |
