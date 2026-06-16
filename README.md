# CloudFormation Drift Detector — Plain English Explanations via Bedrock

Daily automated check across all your CloudFormation stacks. When something drifts — someone manually changed a resource in the console — this doesn't just show you a JSON diff. It explains **what changed, why it matters, and how severe it is**, using Claude Haiku.

---

## The problem this solves

Every team using Infrastructure as Code eventually has someone "quickly fix something in the console." CloudFormation's built-in drift detection shows you this:

```
PropertyPath: /Properties/Tags/0/Value
ExpectedValue: "production"
ActualValue: "prod-temp-fix"
```

That's technically correct and useless. This project turns it into:

![alt text](<Screenshot 2026-06-16 191009.png>)

---

## Architecture

![alt text](image.png)

```
EventBridge (daily 3 AM) → Lambda
                              ├─→ CloudFormation: list stacks, detect drift
                              ├─→ Bedrock Claude Haiku: explain drift in plain English
                              ├─→ DynamoDB: save history (for trend tracking)
                              └─→ SNS: send consolidated alert email
```

---

## Services used (entirely within free tier)

 Lambda ~30 invocations/month, ~2 min each Free (well under 1M req + 400k GB-sec)
 EventBridge  30 cron triggers/month  Free 
 DynamoDB  < 1 MB Free (always-free tier) 
 Bedrock Haiku  ~30 calls/month, ~1k tokens each  ~$0.01/month 
 SNS ~30 emails/month  Free (1000 emails/month free) 

**Total: ~$0.01/month**

---

## Setup

### Prerequisites
```bash
node --version    # v18+
python --version  # 3.12+
aws --version
cdk --version     
```

### Step 1 — Enable Bedrock Claude Haiku (one time, free)
AWS Console → Bedrock → Model access → Enable "Claude Haiku" (anthropic.claude-haiku-3-20240307-v1:0)

### Step 2 — Deploy the drift detector
```bash
cd infra
npm install
cdk bootstrap aws://YOUR_ACCOUNT_ID/ap-south-1  
cdk deploy
```

Copy the outputs:
```
CfnDriftDetectorStack.FunctionName = cfn-drift-checker
CfnDriftDetectorStack.AlertTopicArn = arn:aws:sns:ap-south-1:...
```

### Step 3 — Confirm SNS subscription
Check the email you set in `drift-stack.ts` (`your-email@gmail.com`) and click the confirmation link AWS sends.

### Step 4 — Deploy the test stack (for demo purposes)
```bash
cd ../test-stack
pip install aws-cdk-lib constructs --break-system-packages
cdk deploy SampleDriftTestStack
```

### Step 5 — Manually create drift
Go to AWS Console → EC2 → Security Groups → find `TestSecurityGroup` → Edit inbound rules → Add rule: SSH (port 22) from 0.0.0.0/0 → Save.

This is now drift — the security group has a rule that isn't in the CDK code.

### Step 6 — Run the drift checker manually
```bash
aws lambda invoke --function-name cfn-drift-checker --cli-binary-format raw-in-base64-out out.json

type out.json
```

Check your email within 1-2 minutes — you should receive the drift alert with Claude's explanation.

### Step 7 — Screenshot for your README
- The email alert showing Claude's explanation
- DynamoDB table showing drift history entries
- CloudWatch Logs showing the Lambda execution

---

