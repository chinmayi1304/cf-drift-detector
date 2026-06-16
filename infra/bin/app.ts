#!/usr/bin/env node
import * as cdk from 'aws-cdk-lib';
import { DriftDetectorStack } from '../lib/drift-stack';  // ← was CfnDriftDetectorStack

const app = new cdk.App();
new DriftDetectorStack(app, 'CfnDriftDetectorStack', {
  env: {
    account: process.env.CDK_DEFAULT_ACCOUNT,
    region: process.env.CDK_DEFAULT_REGION,
  },
});