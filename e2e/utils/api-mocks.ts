import { Page, Route } from '@playwright/test';
import fs from 'fs';
import path from 'path';

const LIVE_AUTH_FILE = path.join(__dirname, '../playwright/.auth/user.json');

export function readLiveAuthToken(): string | null {
  try {
    const raw = fs.readFileSync(LIVE_AUTH_FILE, 'utf8');
    const state = JSON.parse(raw) as {
      origins?: Array<{ localStorage?: Array<{ name: string; value: string }> }>;
    };
    for (const origin of state.origins ?? []) {
      for (const item of origin.localStorage ?? []) {
        if (item.name === 'access_token' || item.name === 'authToken') {
          if (item.value && item.value.split('.').length === 3) {
            return item.value;
          }
        }
      }
    }
  } catch {
    // global.setup has not run yet or auth file missing
  }
  return null;
}

/**
 * API Mocking utilities for comprehensive E2E testing
 * Allows testing full workflows without real backend/API keys
 *
 * When SKIP_SERVER=1 or SMOKE=1 (mocked Tier 1 / PR smoke gate): inject fake JWT +
 * intercept API/WS traffic. SMOKE still starts uvicorn for HTML/assets; only API auth
 * is mocked.
 * When the live server is used without SMOKE: rely on playwright storageState from
 * global.setup.ts — never inject MOCK_JWT or WebSocket mocks (that causes server warnings).
 */
export const isMockedE2E = !!(process.env.SKIP_SERVER || process.env.SMOKE);

// ============================================================================
// MOCK DATA
// ============================================================================

/**
 * Valid 3-part JWT for use in all mocked tests.
 * Client-side scripts validate token.split('.').length === 3 before storing;
 * using a bare string like 'mock-token' causes silent redirect to /auth/login.
 */
export const MOCK_JWT = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ1c2VyMSIsImV4cCI6OTk5OTk5OTk5OX0.fake_sig_for_testing';

/** Auth token for the current E2E mode — real JWT on live server, MOCK_JWT when SKIP_SERVER=1. */
export function getE2EAuthToken(): string {
  if (isMockedE2E) {
    return MOCK_JWT;
  }
  const live = readLiveAuthToken();
  if (!live) {
    throw new Error(
      'Live E2E auth token missing. Run the setup project (global.setup.ts) first.',
    );
  }
  return live;
}

export const mockUser = {
  id: 'mock-user-uuid-12345',
  email: 'mockuser@test.com',
  full_name: 'Mock Test User',
  profile_completed: true,
  email_verified: true,
  created_at: new Date().toISOString(),
};

/** Workflow preferences returned by GET/PATCH /api/v1/profile/preferences */
export const mockApplicationPreferences = {
  workflow_gate_threshold: 0.5,
  auto_generate_documents: false,
  cover_letter_tone: 'professional',
  resume_length: 'concise',
  preferred_model: null as string | null,
  preferred_provider: 'gemini',
};

export const mockProfile = {
  user_id: mockUser.id,
  full_name: 'Mock Test User',
  email: mockUser.email,
  city: 'San Francisco',
  state: 'CA',
  country: 'USA',
  professional_title: 'Senior Software Engineer',
  years_experience: 8,
  summary: 'Experienced software engineer with expertise in Python, JavaScript, and cloud technologies.',
  work_experience: [
    {
      company: 'TechCorp Inc',
      job_title: 'Senior Software Engineer',
      start_date: '2020-01',
      end_date: null,
      is_current: true,
      description: 'Led development of microservices architecture.',
    },
  ],
  skills: ['Python', 'JavaScript', 'TypeScript', 'React', 'Node.js', 'PostgreSQL', 'AWS'],
  education: [
    {
      institution: 'UC Berkeley',
      degree: 'BS Computer Science',
      field_of_study: 'Computer Science',
      start_date: '2012-09',
      end_date: '2016-05',
      is_current: false,
    },
  ],
  career_preferences: {
    min_salary: 150000,
    max_salary: 250000,
    job_types: ['full-time'],
    work_arrangements: ['remote', 'hybrid'],
  },
};

/**
 * Matches GET /api/v1/profile/ response shape (`user_info` + `profile_data` + `completion_status`).
 * Dashboard `loadUserData()` reads `completion_status.profile_completed`.
 */
export function buildMockGetProfileResponse(options: { profileCompleted?: boolean } = {}): Record<string, unknown> {
  const profileCompleted = options.profileCompleted !== false;
  const pct = profileCompleted ? 100 : 0;
  const sectionOk = profileCompleted;
  return {
    user_info: {
      id: mockUser.id,
      email: mockUser.email,
      full_name: mockUser.full_name,
      auth_method: 'email',
      profile_completed: profileCompleted,
      has_google_linked: false,
      has_password: true,
      created_at: mockUser.created_at,
      updated_at: mockUser.created_at,
      last_login: null,
    },
    profile_data: { ...mockProfile },
    completion_status: {
      basic_info: sectionOk,
      work_experience: sectionOk,
      education: sectionOk,
      skills_qualifications: sectionOk,
      career_preferences: sectionOk,
      completion_percentage: pct,
      profile_completed: profileCompleted,
    },
  };
}

/** True for GET exactly `/api/v1/profile` or `/api/v1/profile/` (not `/profile/status`, etc.). */
export function isProfileRootDocumentRequest(route: Route): boolean {
  if (route.request().method() !== 'GET') return false;
  const u = new URL(route.request().url());
  const path = u.pathname.replace(/\/$/, '') || '/';
  return path === '/api/v1/profile';
}

export const mockWorkflowSession = {
  session_id: 'mock-session-uuid-12345',
  user_id: mockUser.id,
  status: 'completed',
  workflow_phase: 'completed',
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
  agent_durations: {
    job_analyzer: 3500,
    profile_matching: 5200,
    company_research: 4800,
    resume_advisor: 4100,
    cover_letter_writer: 3900,
  },
};

export const mockJobAnalysis = {
  job_title: 'Senior Software Engineer',
  company_name: 'TechCorp Inc',
  location: 'San Francisco, CA',
  work_arrangement: 'Remote',
  salary_range: '$180,000 - $220,000',
  job_type: 'Full-time',
  experience_required: '5+ years',
  skills_required: ['Python', 'JavaScript', 'AWS', 'PostgreSQL'],
  skills_nice_to_have: ['Kubernetes', 'Machine Learning'],
  responsibilities: [
    'Design and implement scalable backend services',
    'Mentor junior developers',
    'Participate in code reviews',
  ],
  qualifications: [
    "Bachelor's degree in Computer Science",
    '5+ years of software engineering experience',
  ],
  benefits: ['Health insurance', '401k matching', 'Remote work'],
  company_description: 'TechCorp is a leading technology company.',
};

export const mockProfileMatching = {
  overall_score: 85,
  qualification_match: 90,
  skill_match: 88,
  experience_match: 82,
  preference_match: 80,
  gate_decision: 'proceed',
  executive_summary: 'Strong candidate with excellent technical skills matching the role requirements.',
  strengths: [
    'Strong Python and JavaScript experience',
    'Relevant cloud platform experience',
    'Leadership experience matches senior role',
  ],
  gaps: [
    'Limited Kubernetes experience',
    'No ML background mentioned',
  ],
  recommendations: [
    'Highlight cloud migration projects',
    'Emphasize team leadership experience',
  ],
};

export const mockCompanyResearch = {
  company_name: 'TechCorp Inc',
  industry: 'Technology',
  company_size: '500-1000 employees',
  founded: '2010',
  headquarters: 'San Francisco, CA',
  website: 'https://techcorp.example.com',
  culture: {
    values: ['Innovation', 'Collaboration', 'Growth'],
    work_environment: 'Fast-paced startup culture',
    diversity_initiatives: 'Strong DEI programs',
  },
  recent_news: [
    'Raised $50M Series C funding',
    'Expanded to European markets',
  ],
  interview_insights: [
    'Focus on system design questions',
    'Behavioral interviews emphasize teamwork',
  ],
  employee_satisfaction_rating: 4.2,
};

export const mockResumeAdvice = {
  overall_assessment: 'Strong resume that aligns well with the role.',
  key_recommendations: [
    {
      section: 'Summary',
      recommendation: 'Add specific metrics about team leadership',
      priority: 'high',
    },
    {
      section: 'Skills',
      recommendation: 'Add Kubernetes to skills section',
      priority: 'medium',
    },
  ],
  keywords_to_add: ['microservices', 'distributed systems', 'agile'],
  sections_to_emphasize: ['Technical Experience', 'Leadership'],
  formatting_suggestions: [
    'Keep to 2 pages maximum',
    'Use bullet points for achievements',
  ],
};

export const mockCoverLetter = {
  subject_line: 'Application for Senior Software Engineer Position',
  greeting: 'Dear Hiring Manager,',
  opening_paragraph: 'I am excited to apply for the Senior Software Engineer position at TechCorp Inc. With over 8 years of experience in software development and a proven track record of building scalable systems, I am confident I would be a valuable addition to your team.',
  body_paragraphs: [
    'In my current role at Tech Innovations Inc, I have led the development of microservices architecture that improved system performance by 40%. I have extensive experience with Python, JavaScript, and cloud technologies that directly align with your requirements.',
    'I am particularly drawn to TechCorp\'s commitment to innovation and your recent expansion into new markets. I believe my experience in scaling systems and mentoring teams would contribute to your continued growth.',
  ],
  closing_paragraph: 'I would welcome the opportunity to discuss how my skills and experience align with your needs. Thank you for considering my application.',
  signature: 'Sincerely,\nMock Test User',
  full_letter: '', // Will be constructed
};

export const mockInterviewPrep = {
  session_id: mockWorkflowSession.session_id,
  has_interview_prep: true,
  interview_prep: {
    predicted_questions: {
      behavioral: [{ question: 'Tell me about a time you mentored a colleague.' }],
      technical: [{ question: 'How would you design a distributed caching system?' }],
      role_specific: [{ question: 'How would you lead a team of five?' }],
      company_specific: [{ question: 'Why do you want to work at TechCorp?' }],
    },
    concerns: [{ concern: 'Employment gap', how_to_address: 'Explain it as intentional.' }],
    questions_to_ask: [{ question: 'What does success look like in this role?', why_good: 'Shows drive' }],
    pre_interview_checklist: ['Research the company', 'Review the job description'],
    logistics: { what_to_bring: ['Resume', 'Notes'] },
    confidence_boosters: ['You are well-prepared for this interview'],
  },
  generated_at: new Date().toISOString(),
};

export const mockToolResponses = {
  thankYou: {
    subject_line: 'Thank You for the Interview - Senior Software Engineer',
    email_body: 'Dear Sarah,\n\nThank you for taking the time to meet with me today...',
    key_points_referenced: ['Team structure discussion', 'Technical challenges'],
    tone: 'professional',
    generated_at: new Date().toISOString(),
  },
  
  rejectionAnalysis: {
    analysis_summary: 'The rejection appears to be due to strong competition rather than disqualification.',
    likely_reasons: ['Strong candidate pool', 'Slight experience gap in specific area'],
    improvement_suggestions: ['Gain more Kubernetes experience', 'Highlight leadership more'],
    positive_signals: ['They were impressed with technical skills'],
    follow_up_recommended: true,
    follow_up_template: 'Dear Hiring Team,\n\nThank you for the update...',
    encouragement: 'Remember that rejection is part of the process...',
    generated_at: new Date().toISOString(),
  },
  
  referenceRequest: {
    subject_line: 'Would You Be a Reference for Me?',
    email_body: 'Dear John,\n\nI hope this email finds you well...',
    talking_points: ['Remind them of key projects', 'Mention the target role'],
    follow_up_timeline: 'Follow up in 1 week if no response',
    tips: ['Send during business hours', 'Attach updated resume'],
    generated_at: new Date().toISOString(),
  },
  
  jobComparison: {
    executive_summary: 'Both jobs offer strong opportunities with different trade-offs.',
    recommended_job: 'Job 1',
    recommendation_confidence: 'high',
    recommendation_reasoning: 'Better alignment with remote preference and growth goals.',
    jobs_analysis: [
      {
        job_identifier: 'Job 1',
        title: 'Senior Engineer',
        company: 'Startup Inc',
        overall_score: 85,
        scores: {
          compensation: 80,
          career_growth: 90,
          work_life_balance: 85,
        },
        pros: ['Remote work', 'Equity upside'],
        cons: ['Startup risk'],
      },
    ],
    generated_at: new Date().toISOString(),
  },
  
  followUp: {
    subject_line: 'Following Up on Senior Engineer Application',
    email_body: 'Dear Jane,\n\nI wanted to follow up on my application...',
    key_elements: ['Adds value', 'Clear but gentle CTA'],
    tone: 'professional',
    timing_advice: 'Send Tuesday-Thursday morning',
    next_steps: 'Wait 5-7 days before following up again',
    alternative_subject: 'Checking In: Senior Engineer Application',
    stage: 'first_followup',
    generated_at: new Date().toISOString(),
  },
  
  salaryCoach: {
    market_analysis: {
      salary_assessment: 'The offer is 10-15% below market',
      market_position: 'Below market',
      recommended_target: '$165,000-$175,000',
      negotiation_room: 'Likely $10-20k room',
      leverage_assessment: 'Moderate leverage from competing interest',
    },
    strategy_overview: {
      approach: 'Confident but collaborative negotiation',
      key_messages: ['Emphasize unique value', 'Reference market data'],
      timing_recommendation: 'Respond within 48 hours',
      confidence_level: 'high',
    },
    main_script: {
      opening: 'Thank you for the offer. I\'m excited about...',
      value_statement: 'Based on my experience with...',
      counter_offer: 'I was hoping we could discuss...',
      closing: 'I\'m confident we can find a number that works...',
    },
    pushback_responses: [
      { scenario: 'Budget is fixed', response_script: 'Could we flex on start date or bonus?', key_points: ['Stay collaborative'] },
    ],
    alternative_asks: [
      { item: 'Remote days', value: '2 days/week', script: 'Would hybrid flexibility be possible?', likelihood: 'medium' },
    ],
    email_template: {
      subject: 'Re: Offer — Senior Engineer',
      body: 'Thank you for the offer. I would like to discuss the salary range...',
    },
    dos_and_donts: {
      dos: ['Reference market data'],
      donts: ['Issue ultimatums'],
    },
    red_flags: ['Long approval cycles'],
    walk_away_point: 'Below $150,000 total compensation',
    final_tips: ['Get the final offer in writing'],
    job_title: 'Senior Software Engineer',
    company_name: 'TechCorp Inc',
    offered_salary: '$145,000',
    generated_at: new Date().toISOString(),
  },
};

// ============================================================================
// MOCK SETUP FUNCTIONS
// ============================================================================


/**
 * Inject a valid JWT auth token + cookie consent into localStorage
 * before page load. Use this for every test that navigates to an
 * authenticated (dashboard) page without going through the login form.
 */
export async function setupAuth(page: Page): Promise<void> {
  if (!isMockedE2E) {
    const liveToken = readLiveAuthToken();
    if (liveToken) {
      await page.addInitScript((token: string) => {
        localStorage.setItem('access_token', token);
        localStorage.setItem('authToken', token);
      }, liveToken);
    }
    return;
  }
  await page.addInitScript((token: string) => {
    localStorage.setItem('access_token', token);
    localStorage.setItem('authToken', token);
    }, MOCK_JWT);
  await setupWebSocketMock(page);
  await setupProfileMocks(page);
  await setupMinimalDashboardMocks(page);
}

/**
 * Setup all API mocks for comprehensive testing
 */
export async function setupAllMocks(
  page: Page,
  profileOptions?: ProfileMocksOptions,
): Promise<void> {
  if (!isMockedE2E) {
    // Live server: keep real auth + profile; mock only heavy workflow/tools endpoints when needed.
    await setupWorkflowMocks(page);
    await setupToolsMocks(page);
    return;
  }
  // Registered first so it runs last (Playwright LIFO) — blocks unmocked API leaks to live server.
  await setupUnmockedApiGuard(page);
  await setupWebSocketMock(page);
  await setupAuthMocks(page);
  await setupProfileMocks(page, profileOptions);
  await setupWorkflowMocks(page);
  await setupToolsMocks(page);
  await setupOnDemandMocks(page);
  await setupMiscMocks(page);
}

/**
 * Setup mocks for the on-demand application-detail tabs
 * (CV Optimizer, Mock Session, Hiring Outreach). Shapes mirror the
 * Pydantic response models in api/{cv_optimizer,mock_interview,
 * hiring_outreach}.py and the renderers in ui/src/{cv-optimizer,
 * mock-interview,hiring-outreach}/.
 */
export async function setupOnDemandMocks(page: Page): Promise<void> {
  const json = (route: any, body: unknown, status = 200) =>
    route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

  // --- CV Optimizer ---
  await page.route('**/api/v1/cv-optimizer/**', async (route) => {
    const method = route.request().method();
    const url = route.request().url();
    if (url.includes('/status')) {
      return json(route, { session_id: mockWorkflowSession.session_id, has_result: true, is_running: false, best_score: 8.7, completed_at: new Date().toISOString() });
    }
    if (url.includes('/download-cv')) {
      return json(route, { message: 'download handled by UI in tests' });
    }
    if (method === 'POST') {
      return json(route, { session_id: mockWorkflowSession.session_id, status: 'started', message: 'Optimization started' }, 202);
    }
    if (method === 'DELETE') {
      return json(route, { message: 'Deleted' });
    }
    return json(route, {
      session_id: mockWorkflowSession.session_id,
      has_result: true,
      result: {
        optimized_cv: 'Jane Doe — Senior Software Engineer\nOptimized CV body with quantified impact.',
        cover_letter: 'Dear Hiring Manager,\nTailored cover letter.',
        best_score: 8.7,
        best_iteration: 2,
        stop_reason: 'threshold_met',
        gap_analysis: ['Kubernetes experience is light'],
        iteration_history: [
          { iteration: 0, score: 7.9, strengths: ['Strong Python'], gaps: ['Missing metrics'], action_items: ['Add numbers'] },
          { iteration: 1, score: 8.7, strengths: ['Quantified impact'], gaps: [], action_items: [] },
        ],
      },
    });
  });

  // --- Mock Session (Practice Interview) ---
  const mockActive = {
    status: 'asking',
    turns: [{ role: 'interviewer', text: 'Tell me about a hard bug you fixed.' }],
    plan: [{ id: 'p1', text: 'Debugging story' }],
    star_coach: true,
  };
  await page.route('**/api/v1/mock-interview/**', async (route) => {
    const method = route.request().method();
    const url = route.request().url();
    if (method === 'POST' && url.endsWith('/start')) {
      return json(route, { session_id: mockWorkflowSession.session_id, run_id: 'run-1', status: 'asking', speak: 'Tell me about a hard bug you fixed.', seconds_remaining: 900, plan: mockActive.plan, star_coach: true });
    }
    if (method === 'POST' && url.endsWith('/turn')) {
      return json(route, { session_id: mockWorkflowSession.session_id, run_id: 'run-1', status: 'asking', speak: 'What was the impact of that fix?', seconds_remaining: 800, tip: 'Quantify the result.' });
    }
    if (method === 'POST' && url.endsWith('/finish')) {
      return json(route, { session_id: mockWorkflowSession.session_id, run_id: 'run-1', status: 'complete', debrief: { summary: 'Solid debugging story.', scores: { clarity: 8 } }, scores: { clarity: 8 } });
    }
    if (method === 'POST' && url.endsWith('/abort')) {
      return json(route, { session_id: mockWorkflowSession.session_id, run_id: 'run-1', status: 'aborted' });
    }
    if (url.includes('/status')) {
      return json(route, { session_id: mockWorkflowSession.session_id, status: 'asking', is_thinking: false, seconds_remaining: 900, run_id: 'run-1' });
    }
    return json(route, { session_id: mockWorkflowSession.session_id, active: mockActive, history: [], seconds_remaining: 900, is_thinking: false });
  });

  // --- Hiring Outreach ---
  const mockOutreach = {
    summary: 'Two relevant contacts identified.',
    contacts: [{
      name: 'Jane Cohen',
      likely_title: 'Hiring Manager',
      role_type: 'hiring_manager',
      why_them: 'Leads the platform team hiring for this role.',
      confidence: 'high',
      subject_line: 'Your open Senior Engineer role',
      email_body: 'Hi Jane, I saw your team is hiring a Senior Software Engineer...',
      short_message: 'Hi Jane — interested in your Senior Engineer opening.',
    }],
    generated_at: new Date().toISOString(),
  };
  await page.route('**/api/v1/hiring-outreach/**', async (route) => {
    const method = route.request().method();
    if (route.request().url().includes('/status')) {
      return json(route, { session_id: mockWorkflowSession.session_id, has_hiring_outreach: true, is_generating: false, generated_at: mockOutreach.generated_at });
    }
    if (method === 'POST') {
      return json(route, { session_id: mockWorkflowSession.session_id, status: 'completed', message: 'Outreach generated' });
    }
    if (method === 'DELETE') {
      return json(route, { message: 'Deleted' });
    }
    return json(route, { session_id: mockWorkflowSession.session_id, has_hiring_outreach: true, hiring_outreach: mockOutreach, generated_at: mockOutreach.generated_at });
  });
}

/**
 * Minimal dashboard API mocks — prevents authenticated pages from hitting the live server
 * when a spec only calls setupAuth() without setupAllMocks().
 */
export async function setupMinimalDashboardMocks(page: Page): Promise<void> {
  await page.route('**/api/v1/applications/stats/overview', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        total: 0,
        applied: 0,
        interviews: 0,
        offers: 0,
        response_rate: 0,
      }),
    });
  });

  await page.route('**/api/v1/applications', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ applications: [], total: 0, page: 1, per_page: 10, pages: 0 }),
      });
    } else {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'ok' }),
      });
    }
  });
}

/**
 * Catch-all for /api/v1/** — must be registered before specific mocks so specific handlers win.
 * Never use route.continue() in mock handlers; continue() bypasses this guard and hits the server.
 */
export async function setupUnmockedApiGuard(page: Page): Promise<void> {
  await page.route('**/api/v1/**', async (route) => {
    await route.fulfill({
      status: 404,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: 'E2E: unmocked API endpoint',
        path: new URL(route.request().url()).pathname,
      }),
    });
  });
}

/**
 * Setup authentication API mocks
 */
export async function setupAuthMocks(page: Page): Promise<void> {
  // Login
  await page.route('**/api/v1/auth/login', async (route) => {
    const request = route.request();
    const body = request.postDataJSON();
    
    if (body?.email && body?.password) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          access_token: MOCK_JWT,
          token_type: 'bearer',
          user_id: mockUser.id,
          email: body.email,
          profile_completed: true,
        }),
      });
    } else {
      await route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Invalid credentials' }),
      });
    }
  });
  
  // Register
  await page.route('**/api/v1/auth/register', async (route) => {
    const body = route.request().postDataJSON();
    
    await route.fulfill({
      status: 201,
      contentType: 'application/json',
      body: JSON.stringify({
        access_token: MOCK_JWT,
        token_type: 'bearer',
        user_id: mockUser.id,
        email: body?.email || mockUser.email,
        message: 'Registration successful',
      }),
    });
  });
  
  // Verify token — must match GET /api/v1/auth/verify (job-application-assistant checks success)
  await page.route('**/api/v1/auth/verify', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        success: true,
        user_id: mockUser.id,
        email: mockUser.email,
        profile_completed: mockUser.profile_completed,
      }),
    });
  });
  
  // Refresh token
  await page.route('**/api/v1/auth/refresh', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        access_token: MOCK_JWT,
        token_type: 'bearer',
      }),
    });
  });
  
  // Logout
  await page.route('**/api/v1/auth/logout', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ message: 'Logged out successfully' }),
    });
  });

  // Email verification (code-based; GET /auth/verify-email was removed)
  await page.route('**/api/v1/auth/verify-code', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        access_token: MOCK_JWT,
        token_type: 'bearer',
        redirect: '/profile/setup',
        user: { id: mockUser.id, email: mockUser.email, full_name: mockUser.full_name },
      }),
    });
  });
  
  // Resend verification
  await page.route('**/api/v1/auth/resend-verification', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ message: 'Verification email sent' }),
    });
  });
  
  // Google OAuth
  await page.route('**/api/v1/auth/google**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        access_token: MOCK_JWT,
        token_type: 'bearer',
        user_id: mockUser.id,
        email: mockUser.email,
        is_new_user: false,
      }),
    });
  });

  // OAuth status + exchange-code (registered after the google** catchall so
  // LIFO routing lets these specific shapes win over the generic token body)
  await page.route('**/api/v1/auth/oauth/status**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ google_oauth_enabled: false }),
    });
  });
  await page.route('**/api/v1/auth/oauth/exchange-code**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ access_token: MOCK_JWT, profile_completed: true }),
    });
  });
}

/**
 * Options for {@link setupProfileMocks}.
 */
export type ProfileMocksOptions = {
  /** GET /api/v1/profile root — default fully complete (all five sections). */
  mockGetProfileCompleted?: boolean;
};

/**
 * Setup profile API mocks
 */
export async function setupProfileMocks(
  page: Page,
  options?: ProfileMocksOptions,
): Promise<void> {
  const getProfileCompleted = options?.mockGetProfileCompleted !== false;

  // GET /api/v1/profile/ — must match production shape (dashboard reads completion_status)
  await page.route('**/api/v1/profile**', async (route) => {
    if (!isProfileRootDocumentRequest(route)) {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith('/preferences')) {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(mockApplicationPreferences),
        });
        return;
      }
      // Fallback — do not route.continue(); that would hit the live server with an invalid JWT.
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'ok' }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(
        buildMockGetProfileResponse({ profileCompleted: getProfileCompleted }),
      ),
    });
  });

  // Workflow preferences (settings page, navbar-notifications on all dashboard pages)
  await page.route('**/api/v1/profile/preferences', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(mockApplicationPreferences),
    });
  });
  
  // Update basic info
  await page.route('**/api/v1/profile/basic-info', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ message: 'Basic info updated', ...mockProfile }),
    });
  });
  
  // Update work experience
  await page.route('**/api/v1/profile/work-experience', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ message: 'Work experience updated' }),
    });
  });

  // Update education (profile setup step 3)
  await page.route('**/api/v1/profile/education', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ message: 'Education updated' }),
    });
  });
  
  // Update skills (canonical path)
  await page.route('**/api/v1/profile/skills-qualifications', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ message: 'Skills updated' }),
    });
  });
  
  // Update career preferences
  await page.route('**/api/v1/profile/career-preferences', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ message: 'Career preferences updated' }),
    });
  });
  
  // Profile completion status (canonical endpoint)
  await page.route('**/api/v1/profile/status', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        profile_completed: true,
        completion_percentage: 100,
        completed_steps: [
          'basic_info',
          'work_experience',
          'education',
          'skills_qualifications',
          'career_preferences',
        ],
        missing_steps: [],
        next_step: null,
      }),
    });
  });

  // Parse resume
  await page.route('**/api/v1/profile/parse-resume', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        success: true,
        data: mockProfile,
        confidence: 'HIGH',
        processing_time: 1.5,
      }),
    });
  });
  
  // API key management
  await page.route('**/api/v1/profile/api-key**', async (route) => {
    const method = route.request().method();
    
    if (method === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          has_user_key: true,
          has_api_key: true,
          has_credentials: true,
          preferred_provider: 'gemini',
          key_preview: '••••1234',
          providers: { gemini: { has_key: true, key_preview: '••••1234' } },
          models: { gemini: ['gemini-3.8-flash', 'gemini-3.5-flash-lite'], openai: ['gpt-6-luna'], anthropic: ['claude-sonnet-5-5'], ollama: ['gemma4'] },
        }),
      });
    } else if (method === 'POST') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'API key saved successfully' }),
      });
    } else if (method === 'DELETE') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'API key deleted' }),
      });
    }
  });
  
  // Data export
  await page.route('**/api/v1/profile/export', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        user: mockUser,
        profile: mockProfile,
        applications: [],
        exported_at: new Date().toISOString(),
      }),
    });
  });
  
  // Delete account
  await page.route('**/api/v1/profile/delete-account', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ message: 'Account deleted successfully' }),
    });
  });
}

/**
 * Setup workflow API mocks
 */
export async function setupWorkflowMocks(page: Page): Promise<void> {
  // Start workflow
  await page.route('**/api/v1/workflow/start', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        session_id: mockWorkflowSession.session_id,
        status: 'started',
        message: 'Workflow started successfully',
      }),
    });
  });
  
  // Get workflow status
  await page.route('**/api/v1/workflow/status/**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ...mockWorkflowSession,
        job_analysis: mockJobAnalysis,
        profile_matching: mockProfileMatching,
        company_research: mockCompanyResearch,
        resume_advice: mockResumeAdvice,
        cover_letter: mockCoverLetter,
      }),
    });
  });
  
  // LLM usage counters (Settings AI Setup card) — real backend shape
  await page.route('**/api/v1/profile/llm-usage', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        by_model: {},
        total_calls: 0,
        total_input_tokens: 0,
        total_output_tokens: 0,
        total_tokens: 0,
        total_cached_tokens: 0,
      }),
    });
  });

  // Personal access tokens (Settings card)
  await page.route('**/api/v1/auth/tokens', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ tokens: [] }),
    });
  });
  await page.route('**/api/v1/auth/tokens/**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ message: 'Token revoked' }),
    });
  });

  // Get workflow results
  await page.route('**/api/v1/workflow/results/**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        session_id: mockWorkflowSession.session_id,
        status: 'completed',
        job_analysis: mockJobAnalysis,
        profile_matching: mockProfileMatching,
        company_research: mockCompanyResearch,
        resume_advice: mockResumeAdvice,
        cover_letter: mockCoverLetter,
      }),
    });
  });
  
}

/**
 * Setup career tools API mocks
 */
export async function setupToolsMocks(page: Page): Promise<void> {
  // Thank you note
  await page.route('**/api/v1/tools/thank-you', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(mockToolResponses.thankYou),
    });
  });
  
  // Rejection analysis
  await page.route('**/api/v1/tools/rejection-analysis', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(mockToolResponses.rejectionAnalysis),
    });
  });
  
  // Reference request
  await page.route('**/api/v1/tools/reference-request', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(mockToolResponses.referenceRequest),
    });
  });
  
  // Job comparison
  await page.route('**/api/v1/tools/job-comparison', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(mockToolResponses.jobComparison),
    });
  });
  
  // Follow-up stages
  await page.route('**/api/v1/tools/followup-stages', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        stages: [
          { id: 'after_application', name: 'After Application' },
          { id: 'after_interview', name: 'After Interview' },
          { id: 'no_response', name: 'No Response' },
        ],
      }),
    });
  });
  
  // Follow-up generator
  await page.route('**/api/v1/tools/followup', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(mockToolResponses.followUp),
    });
  });
  
  // Salary coach
  await page.route('**/api/v1/tools/salary-coach', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(mockToolResponses.salaryCoach),
    });
  });
}

/**
 * Setup miscellaneous API mocks
 */
export async function setupMiscMocks(page: Page): Promise<void> {
  // Applications list
  await page.route('**/api/v1/applications/stats/overview', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        total: 1,
        applied: 0,
        interviews: 0,
        offers: 0,
        response_rate: 0,
      }),
    });
  });

  await page.route('**/api/v1/applications', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          applications: [
            {
              id: 'app-uuid-1',
              session_id: mockWorkflowSession.session_id,
              job_title: mockJobAnalysis.job_title,
              company_name: mockJobAnalysis.company_name,
              status: 'completed',
              match_score: mockProfileMatching.overall_score,
              created_at: new Date().toISOString(),
            },
          ],
          total: 1,
        }),
      });
    }
  });
  
  // Single application
  await page.route('**/api/v1/applications/**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        id: 'app-uuid-1',
        session_id: mockWorkflowSession.session_id,
        job_title: mockJobAnalysis.job_title,
        company_name: mockJobAnalysis.company_name,
        status: 'completed',
        match_score: mockProfileMatching.overall_score,
        job_analysis: mockJobAnalysis,
        profile_matching: mockProfileMatching,
        cover_letter: mockCoverLetter,
        resume_advice: mockResumeAdvice,
      }),
    });
  });
  
  // Interview prep
  await page.route('**/api/v1/interview-prep/**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(mockInterviewPrep),
    });
  });
  
  // Admin endpoints (for completeness)
  await page.route('**/api/v1/admin/**', async (route) => {
    await route.fulfill({
      status: 403,
      contentType: 'application/json',
      body: JSON.stringify({ detail: 'Admin access required' }),
    });
  });
}

/**
 * Setup WebSocket mock
 */
export async function setupWebSocketMock(page: Page): Promise<void> {
  // Intercept WebSocket connection attempts
  await page.addInitScript(() => {
    class MockWebSocket {
      url: string;
      readyState: number = 1; // OPEN
      onopen: ((ev: Event) => void) | null = null;
      onmessage: ((ev: MessageEvent) => void) | null = null;
      onclose: ((ev: CloseEvent) => void) | null = null;
      onerror: ((ev: Event) => void) | null = null;
      
      constructor(url: string) {
        this.url = url;
        
        // Simulate connection
        setTimeout(() => {
          if (this.onopen) {
            this.onopen(new Event('open'));
          }
        }, 100);
        
        // Simulate workflow progress messages
        if (url.includes('/workflow/')) {
          const agents = ['job_analyzer', 'profile_matching', 'company_research', 'resume_advisor', 'cover_letter_writer'];
          let index = 0;
          
          const sendProgress = () => {
            if (index < agents.length && this.onmessage) {
              this.onmessage(new MessageEvent('message', {
                data: JSON.stringify({
                  type: 'agent_update',
                  agent_name: agents[index],
                  status: 'completed',
                  progress: ((index + 1) / agents.length) * 100,
                }),
              }));
              index++;
              
              if (index < agents.length) {
                setTimeout(sendProgress, 500);
              } else {
                // Send completion
                setTimeout(() => {
                  if (this.onmessage) {
                    this.onmessage(new MessageEvent('message', {
                      data: JSON.stringify({
                        type: 'workflow_complete',
                        status: 'completed',
                        match_score: 85,
                      }),
                    }));
                  }
                }, 500);
              }
            }
          };
          
          setTimeout(sendProgress, 500);
        }
      }
      
      send(data: string): void {
        console.log('MockWebSocket send:', data);
      }
      
      close(): void {
        this.readyState = 3; // CLOSED
        if (this.onclose) {
          this.onclose(new CloseEvent('close'));
        }
      }
    }
    
    (window as any).WebSocket = MockWebSocket;
  });
}

/**
 * Clear all mocks
 */
export async function clearAllMocks(page: Page): Promise<void> {
  await page.unrouteAll();
}
