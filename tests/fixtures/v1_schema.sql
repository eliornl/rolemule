-- v1 schema (pre-v2) DDL snapshot, used by test_db_migrations v1->v2 upgrade test.
CREATE TABLE job_applications (
	id CHAR(32) NOT NULL, 
	user_id CHAR(32) NOT NULL, 
	session_id VARCHAR(36), 
	job_title VARCHAR(500), 
	company_name VARCHAR(500), 
	job_url TEXT, 
	match_score FLOAT, 
	status VARCHAR(50) NOT NULL, 
	applied_date DATETIME, 
	response_date DATETIME, 
	notes TEXT, 
	deleted_at DATETIME, 
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
	FOREIGN KEY(session_id) REFERENCES workflow_sessions (session_id) ON DELETE SET NULL
);
CREATE TABLE personal_access_tokens (
	id CHAR(32) NOT NULL, 
	user_id CHAR(32) NOT NULL, 
	name VARCHAR(100) NOT NULL, 
	token_prefix VARCHAR(20) NOT NULL, 
	token_hash VARCHAR(64) NOT NULL, 
	expires_at DATETIME, 
	last_used_at DATETIME, 
	revoked_at DATETIME, 
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE TABLE user_profiles (
	id CHAR(32) NOT NULL, 
	user_id CHAR(32) NOT NULL, 
	city VARCHAR(100), 
	state VARCHAR(100), 
	country VARCHAR(100), 
	professional_title VARCHAR(200), 
	years_experience INTEGER, 
	summary TEXT, 
	is_student BOOLEAN NOT NULL, 
	phone VARCHAR(40), 
	linkedin_url VARCHAR(500), 
	github_url VARCHAR(500), 
	portfolio_url VARCHAR(500), 
	work_experience JSON, 
	education JSON, 
	skills JSON, 
	desired_salary_range JSON, 
	desired_company_sizes JSON, 
	job_types JSON, 
	work_arrangements JSON, 
	willing_to_relocate BOOLEAN NOT NULL, 
	requires_visa_sponsorship BOOLEAN NOT NULL, 
	work_authorization VARCHAR(40), 
	has_security_clearance BOOLEAN NOT NULL, 
	max_travel_preference VARCHAR(50), 
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE TABLE user_resume_assets (
	id CHAR(32) NOT NULL, 
	user_id CHAR(32) NOT NULL, 
	storage_relative_path VARCHAR(512) NOT NULL, 
	original_filename VARCHAR(255) NOT NULL, 
	mime_type VARCHAR(100) NOT NULL, 
	byte_size BIGINT NOT NULL, 
	sha256_hex VARCHAR(64), 
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE TABLE user_workflow_preferences (
	id CHAR(32) NOT NULL, 
	user_id CHAR(32) NOT NULL, 
	workflow_gate_threshold FLOAT NOT NULL, 
	auto_generate_documents BOOLEAN NOT NULL, 
	cover_letter_tone VARCHAR(32) NOT NULL, 
	resume_length VARCHAR(16) NOT NULL, 
	preferred_model VARCHAR(64), 
	preferred_provider VARCHAR(32), 
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE TABLE users (
	id CHAR(32) NOT NULL, 
	email VARCHAR(255) NOT NULL, 
	password_hash VARCHAR(255), 
	auth_method VARCHAR(50) NOT NULL, 
	full_name VARCHAR(255) NOT NULL, 
	profile_completed BOOLEAN NOT NULL, 
	profile_completion_percentage INTEGER NOT NULL, 
	is_admin BOOLEAN NOT NULL, 
	email_verified BOOLEAN NOT NULL, 
	email_verified_at DATETIME, 
	google_id VARCHAR(255), 
	gemini_api_key_encrypted TEXT, 
	openai_api_key_encrypted TEXT, 
	anthropic_api_key_encrypted TEXT, 
	last_login DATETIME, 
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_users_local_auth_has_password CHECK ((auth_method != 'local') OR (password_hash IS NOT NULL))
);
CREATE TABLE workflow_sessions (
	id CHAR(32) NOT NULL, 
	session_id VARCHAR(36) NOT NULL, 
	user_id CHAR(32) NOT NULL, 
	workflow_status VARCHAR(50) NOT NULL, 
	current_phase VARCHAR(50) NOT NULL, 
	current_agent VARCHAR(100), 
	agent_status JSON, 
	completed_agents JSON, 
	failed_agents JSON, 
	error_messages JSON, 
	warning_messages JSON, 
	job_input_data JSON, 
	user_data JSON, 
	job_analysis JSON, 
	company_research JSON, 
	profile_matching JSON, 
	resume_recommendations JSON, 
	cover_letter JSON, 
	interview_prep JSON, 
	cv_optimization JSON, 
	mock_interview JSON, 
	hiring_outreach JSON, 
	processing_start_time DATETIME, 
	processing_end_time DATETIME, 
	agent_start_times JSON, 
	agent_durations JSON, 
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE INDEX ix_job_applications_created_at ON job_applications (created_at);
CREATE INDEX ix_job_applications_deleted_at ON job_applications (deleted_at);
CREATE INDEX ix_job_applications_session_id ON job_applications (session_id);
CREATE INDEX ix_job_applications_status ON job_applications (status);
CREATE INDEX ix_job_applications_user_created ON job_applications (user_id, created_at);
CREATE INDEX ix_job_applications_user_id ON job_applications (user_id);
CREATE INDEX ix_job_applications_user_score ON job_applications (user_id, match_score);
CREATE INDEX ix_job_applications_user_status ON job_applications (user_id, status);
CREATE UNIQUE INDEX ix_personal_access_tokens_token_hash ON personal_access_tokens (token_hash);
CREATE INDEX ix_personal_access_tokens_user_id ON personal_access_tokens (user_id);
CREATE UNIQUE INDEX ix_user_profiles_user_id ON user_profiles (user_id);
CREATE UNIQUE INDEX ix_user_resume_assets_user_id ON user_resume_assets (user_id);
CREATE UNIQUE INDEX ix_user_workflow_preferences_user_id ON user_workflow_preferences (user_id);
CREATE UNIQUE INDEX ix_users_email ON users (email);
CREATE UNIQUE INDEX ix_users_google_id ON users (google_id);
CREATE UNIQUE INDEX ix_workflow_sessions_session_id ON workflow_sessions (session_id);
CREATE INDEX ix_workflow_sessions_user_id ON workflow_sessions (user_id);
CREATE INDEX ix_workflow_user_created ON workflow_sessions (user_id, created_at);
CREATE INDEX ix_workflow_user_status ON workflow_sessions (user_id, workflow_status);
CREATE UNIQUE INDEX uq_user_job_company_active ON job_applications (user_id, job_title, company_name) WHERE deleted_at IS NULL;
