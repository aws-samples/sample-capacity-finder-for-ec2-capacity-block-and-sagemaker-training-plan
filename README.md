# AWS EC2 Capacity Blocks and SageMaker Training Plans Finder

> [!IMPORTANT]
> Since November 2026, the Amazon EC2 console supports [searching Capacity Blocks for ML across multiple instance types and AWS Regions](https://aws.amazon.com/about-aws/whats-new/2026/11/ec2-capacity-blocks-ml-flex-search/) in a single search.
> If you only need EC2 Capacity Blocks, the [EC2 console](https://console.aws.amazon.com/ec2/home#CreateCapacityBlockReservation:) is the simplest option.
> This sample supports both EC2 Capacity Blocks and SageMaker Training Plans.

🔎 A Streamlit app for exploring available AWS [EC2 Capacity Blocks](https://aws.amazon.com/ec2/capacityblocks/) and [SageMaker Training Plans](https://docs.aws.amazon.com/sagemaker/latest/dg/reserve-capacity-with-training-plans.html) across regions and instance types.

<img src="./assets/app-screenshot.png" alt="App Screenshot" width="1000">


[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Streamlit](https://img.shields.io/badge/Streamlit-1.49+-brightgreen)](https://streamlit.io)
[![Python](https://img.shields.io/badge/python-3.13%2B-blue)](https://www.python.org/)

## Very Quick Start

```bash
git clone https://github.com/aws-samples/sample-capacity-finder-for-ec2-capacity-block-and-sagemaker-training-plan.git
cd sample-capacity-finder-for-ec2-capacity-block-and-sagemaker-training-plan
uv run --python 3.13 --with-requirements requirements.txt streamlit run app.py
```

Prerequisites:
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/) installed
- AWS credentials configured (e.g. `aws configure`, an `AWS_PROFILE`, or `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` env vars)
- AWS IAM permissions: `ec2:DescribeCapacityBlockOfferings`, `ec2:DescribeAvailabilityZones`, `sagemaker:SearchTrainingPlanOfferings`, `sts:GetCallerIdentity`

## Features

- **Find offerings**: EC2 Capacity Blocks or SageMaker Training Plans for the duration chosen in the sidebar.
- **Find longest duration**: the longest block you can reserve in each selected region and instance type. Asks for 182 days first, then binary-searches the valid durations (about 6 API calls per region). Results stay in the selected regions.
- **Search window**: the sidebar shows the latest start and end dates AWS allows for *your* account. Searches outside that window are rejected by the EC2 API.

## MCP server (use from Kiro, Claude, or any MCP client)

`mcp_server.py` lets a chat assistant answer questions like *"longest p5.48xlarge block in Tokyo starting 2027-01-01, EC2 and SageMaker"*. It runs locally over stdio, uses your AWS credentials, and only makes read-only describe/search calls (it never purchases).

| Tool | What it does |
|---|---|
| `list_supported` | Supported regions, instance types and durations |
| `find_longest_duration` | Longest reservable block for one region + instance type (`source`: `ec2` or `sagemaker`) |
| `find_capacity_blocks` | EC2 Capacity Block offerings for an exact duration |
| `find_training_plans` | SageMaker Training Plan offerings for an exact duration |

Regions accept codes or city names (`ap-northeast-1` or `Tokyo`).

### 1. Clone and note the absolute path

```bash
git clone https://github.com/aws-samples/sample-capacity-finder-for-ec2-capacity-block-and-sagemaker-training-plan.git
cd sample-capacity-finder-for-ec2-capacity-block-and-sagemaker-training-plan
pwd   # use this path below as <REPO_PATH>
```

### 2. Check it starts

```bash
uv run --python 3.13 --with mcp --with "boto3>=1.43.36" python -c "import sys; sys.path.insert(0, '.'); import mcp_server; print('ok')"
```

### 3. Add it to your MCP client

The server entry is the same for every client. Replace `<REPO_PATH>`, and set `AWS_PROFILE` to the profile you want (or remove `env` to use your default credentials):

```json
{
  "mcpServers": {
    "capacity-finder": {
      "command": "uv",
      "args": ["run", "--python", "3.13", "--with", "mcp", "--with", "boto3>=1.43.36",
               "python", "<REPO_PATH>/mcp_server.py"],
      "env": { "AWS_PROFILE": "default" }
    }
  }
}
```

| Client | Where the config goes |
|---|---|
| Kiro | `~/.kiro/settings/mcp.json` (all workspaces) or `.kiro/settings/mcp.json` (one workspace) |
| Claude Desktop | macOS `~/Library/Application Support/Claude/claude_desktop_config.json`, Windows `%APPDATA%\Claude\claude_desktop_config.json` |
| Claude Code | `claude mcp add capacity-finder -e AWS_PROFILE=default -- uv run --python 3.13 --with mcp --with "boto3>=1.43.36" python <REPO_PATH>/mcp_server.py` |

If the client can't find `uv`, use its full path (`which uv`) as `command`.

### 4. Restart the client and ask

> Longest p5.48xlarge block in Tokyo starting 2027-01-01, EC2 and SageMaker

The server loads the code once at startup, so restart (or reload the MCP server) after `git pull`.

### Troubleshooting

| Error | Meaning |
|---|---|
| `Unknown parameter in input: "AllAvailabilityZones"` | Old boto3. Keep `boto3>=1.43.36` in the args |
| `The start date is not valid … must be before …` | Outside your account's Capacity Block search window (shown in the app sidebar) |
| `CapacityBlockDescribeLimitExceeded` | Your account isn't enabled for Capacity Blocks for that instance type. Ask AWS Support / your account team |
| `RequestLimitExceeded` / `ThrottlingException` | API throttling. The tools retry; narrow the regions if it persists |

## Quick Start

1. **Clone the repository**
   ```bash
   git clone <Repo URL>
   cd <Repo folder>
   ```

2. **Install dependencies**
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure AWS credentials**

   The app requires the following AWS IAM permissions:
   - `ec2:DescribeCapacityBlockOfferings`
   - `ec2:DescribeAvailabilityZones`
   - `sagemaker:SearchTrainingPlanOfferings`

   ```bash
   aws configure

   # or set environment variables
   export AWS_ACCESS_KEY_ID=your_key
   export AWS_SECRET_ACCESS_KEY=your_secret
   ```

4. **Run the application**
   ```bash
   streamlit run app.py
   ```

## Additional
- (Optional) Create and activate a virtual environment:
```
python -m venv venv
source venv/bin/activate
```
- Example of a minimal IAM policy:
```
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "ec2:DescribeCapacityBlockOfferings",
        "ec2:DescribeAvailabilityZones",
        "sagemaker:SearchTrainingPlanOfferings"
      ],
      "Resource": "*"
    }
  ]
}
```

