import * as cdk from "aws-cdk-lib";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as events from "aws-cdk-lib/aws-events";
import * as targets from "aws-cdk-lib/aws-events-targets";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as sns from "aws-cdk-lib/aws-sns";
import * as sns_subs from "aws-cdk-lib/aws-sns-subscriptions";
import * as iam from "aws-cdk-lib/aws-iam";
import { Construct } from "constructs";
import * as path from "path";

export class DriftDetectorStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props?: cdk.StackProps) {
    super(scope, id, props);

    const historyTable = new dynamodb.Table(this, "DriftHistoryTable", {
      tableName: "drift-history",
      partitionKey: { name: "stackName", type: dynamodb.AttributeType.STRING },
      sortKey: { name: "detectedAt", type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });

    const alertTopic = new sns.Topic(this, "DriftAlertTopic", {
      topicName: "cfn-drift-alerts",
    });
    // Replace with your email- AWS sends a confirmation link
    alertTopic.addSubscription(new sns_subs.EmailSubscription("deshmanechinmayi@gmail.com"));

    // IAM role: least privilege, read-only on CloudFormation 
    // this Lambda never modifies stacks.Detecting and explaining drift is read-only by design.
    const lambdaRole = new iam.Role(this, "DriftLambdaRole", {
      assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
      managedPolicies: [
        iam.ManagedPolicy.fromAwsManagedPolicyName(
          "service-role/AWSLambdaBasicExecutionRole"
        ),
      ],
    });

    lambdaRole.addToPolicy(new iam.PolicyStatement({
      sid: "CloudFormationReadOnly",
      actions: [
        "cloudformation:ListStacks",
        "cloudformation:DescribeStacks",
        "cloudformation:DetectStackDrift",
        "cloudformation:DetectStackResourceDrift",
        "cloudformation:DescribeStackDriftDetectionStatus",
        "cloudformation:DescribeStackResourceDrifts",
      ],
      resources: ["*"], 
    }));

    lambdaRole.addToPolicy(new iam.PolicyStatement({
      sid: "BedrockHaikuOnly",
      actions: ["bedrock:InvokeModel"],
      resources: [
        "arn:aws:bedrock:*::foundation-model/anthropic.claude-3-haiku-20240307-v1:0",
      ],
    }));

    historyTable.grantReadWriteData(lambdaRole);
    alertTopic.grantPublish(lambdaRole);

    // Lambda- Timeout 5 min: drift detection on multiple stacks is asynchronous 
    const driftCheckerFn = new lambda.Function(this, "DriftCheckerFunction", {
      functionName: "cfn-drift-checker",
      runtime: lambda.Runtime.PYTHON_3_12,
      handler: "main.lambda_handler",
      code: lambda.Code.fromAsset(path.join(__dirname, "../../lambda")),
      timeout: cdk.Duration.minutes(5),
      memorySize: 256,
      role: lambdaRole,
      environment: {
        HISTORY_TABLE: historyTable.tableName,
        ALERT_TOPIC_ARN: alertTopic.topicArn,
        BEDROCK_REGION: this.region,
        MODEL_ID: "anthropic.claude-3-haiku-20240307-v1:0",
        // Empty = monitor ALL stacks in the account
        STACK_NAME_FILTER: "",
        SKIP_TAG_KEY: "drift-monitoring",
        SKIP_TAG_VALUE: "disabled",
      },
      tracing: lambda.Tracing.ACTIVE,
    });

    const schedule = new events.Rule(this, "DailyDriftCheck", {
      schedule: events.Schedule.cron({ hour: "3", minute: "0" }), // 3 AM daily
      description: "Trigger CloudFormation drift detection across all stacks",
    });
    schedule.addTarget(new targets.LambdaFunction(driftCheckerFn));

    // Outputs
    new cdk.CfnOutput(this, "FunctionName", {
      value: driftCheckerFn.functionName,
      description: "Invoke this manually to test: aws lambda invoke --function-name <name> out.json",
    });
    new cdk.CfnOutput(this, "HistoryTableName", {
      value: historyTable.tableName,
    });
    new cdk.CfnOutput(this, "AlertTopicArn", {
      value: alertTopic.topicArn,
      description: "Confirm the email subscription sent to your inbox",
    });
  }
}
