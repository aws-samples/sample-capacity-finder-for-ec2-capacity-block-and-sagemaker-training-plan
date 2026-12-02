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

This is a single-file Streamlit app. Run it directly with:
```bash
uvx --python 3.13 --with boto3==1.43.36 --with pandas==2.3.2 --with numpy==2.3.5 --with pyarrow==21.0.0 --from streamlit==1.54.0 streamlit run https://raw.githubusercontent.com/aws-samples/sample-capacity-finder-for-ec2-capacity-block-and-sagemaker-training-plan/main/app.py
```

Prerequisites:
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/) installed (provides the `uvx` command)
- AWS credentials configured (e.g. `aws configure`, or `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` env vars)
- AWS IAM permissions: `ec2:DescribeCapacityBlockOfferings`, `ec2:DescribeAvailabilityZones`, `sagemaker:SearchTrainingPlanOfferings`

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

## Find longest duration

Each service has two buttons:
- **Find offerings** searches for the duration chosen in the sidebar.
- **Find longest duration** ignores that duration. It finds the longest block you can reserve in each selected region and instance type. It asks for 182 days first, then binary-searches the valid durations, which takes about 6 API calls per region and instance type.

Results stay in the selected regions. The sidebar also shows how far ahead AWS lets your account search. Dates outside that window are rejected by the EC2 API.

## MCP server

`mcp_server.py` lets an MCP client (Kiro, Claude Desktop, Claude Code and others) answer questions like *"longest p5.48xlarge block in Tokyo starting 2027-01-01, EC2 and SageMaker"*.
- It runs locally over stdio and uses your AWS credentials.
- It only makes the read-only calls `DescribeCapacityBlockOfferings` and `SearchTrainingPlanOfferings`.
- Its tools are `list_supported`, `find_longest_duration`, `find_capacity_blocks` and `find_training_plans`.

1. Clone the repo and note the absolute path (`pwd`).
2. Add this to your MCP client config. Replace `<REPO_PATH>`, and set `AWS_PROFILE` or remove `env` to use your default credentials:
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
   The config file is `~/.kiro/settings/mcp.json` for Kiro, and `~/Library/Application Support/Claude/claude_desktop_config.json` for Claude Desktop on macOS. For Claude Code, run:
   `claude mcp add capacity-finder -- uv run --python 3.13 --with mcp --with "boto3>=1.43.36" python <REPO_PATH>/mcp_server.py`
3. Restart the client. If it can't find `uv`, use the full path from `which uv` as the command.

Keep `boto3>=1.43.36`. Older versions fail with `Unknown parameter in input: "AllAvailabilityZones"`.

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

