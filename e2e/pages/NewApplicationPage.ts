import { Page, Locator, expect } from '@playwright/test';
import { BasePage } from './BasePage';

/**
 * New Application page object (job analysis workflow)
 */
export class NewApplicationPage extends BasePage {
  readonly url = '/dashboard/new-application';
  
  // Step 1 - Basic Info
  readonly jobTitleInput: Locator;
  readonly companyNameInput: Locator;
  readonly nextStepButton: Locator;
  
  // Step 2 - Input methods
  readonly urlInput: Locator;
  readonly textInput: Locator;
  readonly fileInput: Locator;
  
  // Tabs/toggle
  readonly urlTab: Locator;
  readonly textTab: Locator;
  readonly fileTab: Locator;
  
  // Actions
  readonly analyzeButton: Locator;
  readonly clearButton: Locator;
  
  // Progress
  readonly progressBar: Locator;
  readonly progressStatus: Locator;
  readonly agentStatus: Locator;
  readonly currentAgent: Locator;
  
  // Results
  readonly resultsSection: Locator;
  readonly matchScore: Locator;
  readonly jobTitle: Locator;
  readonly companyName: Locator;
  readonly coverLetterSection: Locator;
  readonly resumeAdviceSection: Locator;
  
  // Actions on results
  readonly viewDetailsButton: Locator;
  readonly copyButton: Locator;
  readonly downloadButton: Locator;
  readonly interviewPrepButton: Locator;
  
  constructor(page: Page) {
    super(page);
    
    // Step 1 - Basic Info
    this.jobTitleInput = page.locator('#jobTitleInput, #jobTitle, input[placeholder*="Job title"], input[placeholder*="Job Title"]');
    this.companyNameInput = page.locator('#companyNameInput, #companyName, input[placeholder*="Company"]');
    this.nextStepButton = page.locator('button:has-text("Next")');
    
    // Step 2 - Input methods
    this.urlInput = page.locator('#jobUrl');
    this.textInput = page.locator('#jobDescription');
    this.fileInput = page.locator('input[type="file"]');
    
    // Tabs (buttons that switch between input methods)
    this.urlTab = page.locator('.method-tab:has-text("URL"), button[onclick*="switchTab(\'url\')"]');
    this.textTab = page.locator('.method-tab:has-text("Manual"), .method-tab:has-text("Paste"), button[onclick*="switchTab(\'manual\')"]');
    this.fileTab = page.locator('.method-tab:has-text("File"), .method-tab:has-text("Upload"), button[onclick*="switchTab(\'file\')"]');
    
    // Actions
    this.analyzeButton = page.locator('button:has-text("Create Application"), button[onclick*="processApplication"], button:has-text("Analyze")');
    this.clearButton = page.locator('button:has-text("Clear"), button:has-text("Reset")');
    
    // Progress
    this.progressBar = page.locator('.progress-bar, .progress, [role="progressbar"]');
    this.progressStatus = page.locator('.progress-status, .status-message, [class*="status"]');
    this.agentStatus = page.locator('.agent-status, .workflow-status');
    this.currentAgent = page.locator('.current-agent, .active-agent');
    
    // Results
    this.resultsSection = page.locator('.results-section, .analysis-results, [class*="result"]');
    this.matchScore = page.locator('.match-score, .fit-score, [class*="score"]');
    this.jobTitle = page.locator('.job-title, [class*="title"]');
    this.companyName = page.locator('.company-name, [class*="company"]');
    this.coverLetterSection = page.locator('.cover-letter, [class*="cover-letter"]');
    this.resumeAdviceSection = page.locator('.resume-advice, [class*="resume"]');
    
    // Actions on results
    this.viewDetailsButton = page.locator('button:has-text("View Details"), button:has-text("View")');
    this.copyButton = page.locator('button:has-text("Copy"), .copy-btn');
    this.downloadButton = page.locator('button:has-text("Download"), .download-btn');
    this.interviewPrepButton = page.locator('button:has-text("Interview"), a:has-text("Interview")');
  }
  
  /**
   * Navigate to new application page
   */
  async navigate() {
    await this.goto(this.url);
    await this.waitForPageLoad();
  }
  
  /**
   * Complete Step 1 (Basic Info) and proceed to Step 2
   */
  async completeStep1(jobTitle: string = 'Software Engineer', companyName: string = 'Test Company') {
    if (await this.jobTitleInput.isVisible({ timeout: 3000 }).catch(() => false)) {
      await this.jobTitleInput.fill(jobTitle);
    }
    if (await this.companyNameInput.isVisible({ timeout: 3000 }).catch(() => false)) {
      await this.companyNameInput.fill(companyName);
    }
  }
  
  /**
   * Switch to URL input tab
   */
  async selectUrlInput() {
    // Try clicking the URL tab
    if (await this.urlTab.isVisible().catch(() => false)) {
      await this.urlTab.click();
    }
    await expect(this.urlInput).toBeVisible({ timeout: 5000 });
  }
  
  /**
   * Switch to text input tab
   */
  async selectTextInput() {
    // Try clicking the manual/text tab
    if (await this.textTab.isVisible().catch(() => false)) {
      await this.textTab.click();
      await this.page.waitForTimeout(300);
    }
    await expect(this.textInput).toBeVisible({ timeout: 5000 });
  }
  
}
