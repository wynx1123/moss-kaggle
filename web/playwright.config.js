import {defineConfig} from '@playwright/test';
export default defineConfig({
  testDir:'./tests/e2e',
  fullyParallel:true,
  forbidOnly:Boolean(process.env.CI),
  retries:process.env.CI?1:0,
  workers:2,
  timeout:30000,
  outputDir:'../output/playwright/test-results',
  snapshotPathTemplate:'{testDir}/__screenshots__/{projectName}/{arg}{ext}',
  reporter:[['list'],['html',{outputFolder:'../output/playwright/report',open:'never'}],['junit',{outputFile:'../output/playwright/results.xml'}]],
  expect:{timeout:8000,toHaveScreenshot:{animations:'disabled',caret:'hide',maxDiffPixels:50,threshold:0.1}},
  use:{baseURL:'http://127.0.0.1:5189',browserName:'chromium',locale:'zh-CN',timezoneId:'Asia/Shanghai',colorScheme:'dark',reducedMotion:'reduce',deviceScaleFactor:1,trace:'retain-on-failure',screenshot:'only-on-failure'},
  projects:[{name:'desktop',use:{viewport:{width:1440,height:1000}}},{name:'mobile',use:{viewport:{width:390,height:844},isMobile:true,hasTouch:true}}],
  webServer:{command:'node tests/e2e/serve-demo.mjs',url:'http://127.0.0.1:5189/__health',reuseExistingServer:!process.env.CI,timeout:15000},
});
