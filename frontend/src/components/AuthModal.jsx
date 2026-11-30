import { useState, useEffect } from 'react';
import {
  loginUser,
  registerUser,
  fetchCurrentUser,
  updateUserProfile,
  changeUserPassword,
  deleteUserAccount,
  fetchUserStorage,
} from '../api.js';

export default function AuthModal({
  isOpen,
  onClose,
  onAuthSuccess,
  onProfileUpdated,
  onAccountDeleted,
  user = null,
  initialTab = 'login',
}) {
  const [activeTab, setActiveTab] = useState(initialTab);
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');

  // Account management state
  const [accountSection, setAccountSection] = useState('profile'); // 'profile' | 'security'
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmNewPassword, setConfirmNewPassword] = useState('');
  const [storageStats, setStorageStats] = useState(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const [error, setError] = useState('');
  const [successMsg, setSuccessMsg] = useState('');
  const [isLoading, setIsLoading] = useState(false);

  const isAccountMode = Boolean(user) && (initialTab === 'account' || activeTab === 'account');

  useEffect(() => {
    if (isOpen) {
      setError('');
      setSuccessMsg('');
      setConfirmDelete(false);
      setPassword('');
      setConfirmPassword('');
      setCurrentPassword('');
      setNewPassword('');
      setConfirmNewPassword('');

      if (user && initialTab === 'account') {
        setActiveTab('account');
        setAccountSection('profile');
        setUsername(user.username || '');
        setEmail(user.email || '');
        fetchUserStorage().then((data) => {
          if (data) setStorageStats(data);
        });
      } else {
        setActiveTab(initialTab === 'account' ? 'login' : initialTab);
        setUsername('');
        setEmail('');
        setStorageStats(null);
      }
    } else {
      setUsername('');
      setEmail('');
      setPassword('');
      setConfirmPassword('');
      setError('');
      setSuccessMsg('');
      setConfirmDelete(false);
    }
  }, [isOpen, initialTab, user]);

  useEffect(() => {
    function handleKeyDown(e) {
      if (e.key === 'Escape' && isOpen) {
        onClose();
      }
    }
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  async function handleAuthSubmit(e) {
    e.preventDefault();
    setError('');
    setSuccessMsg('');

    const cleanUser = username.trim();
    const cleanEmail = email.trim().toLowerCase();

    if (!cleanUser) {
      setError(activeTab === 'login' ? 'Please enter your username or email.' : 'Please enter a username.');
      return;
    }
    if (!password) {
      setError('Please enter your password.');
      return;
    }

    if (activeTab === 'register') {
      if (!cleanEmail) {
        setError('Please enter your email.');
        return;
      }
      if (password.length < 6) {
        setError('Password must be at least 6 characters.');
        return;
      }
      if (password !== confirmPassword) {
        setError('Passwords do not match.');
        return;
      }
    }

    setIsLoading(true);
    try {
      if (activeTab === 'register') {
        await registerUser(cleanUser, cleanEmail, password);
      }
      const loginData = await loginUser(cleanUser, password);
      const userProfile = await fetchCurrentUser();
      onAuthSuccess?.(loginData.access_token, userProfile || { username: cleanUser });
      onClose();
    } catch (err) {
      setError(err.message || 'Authentication failed. Please try again.');
    } finally {
      setIsLoading(false);
    }
  }

  async function handleProfileUpdate(e) {
    e.preventDefault();
    setError('');
    setSuccessMsg('');

    const cleanUser = username.trim();
    const cleanEmail = email.trim().toLowerCase();
    if (!cleanUser || !cleanEmail) {
      setError('Username and email are required.');
      return;
    }

    setIsLoading(true);
    try {
      const updated = await updateUserProfile({ username: cleanUser, email: cleanEmail });
      onProfileUpdated?.(updated);
      setSuccessMsg('Profile updated successfully.');
    } catch (err) {
      setError(err.message || 'Could not update profile.');
    } finally {
      setIsLoading(false);
    }
  }

  async function handlePasswordChange(e) {
    e.preventDefault();
    setError('');
    setSuccessMsg('');

    if (!currentPassword || !newPassword) {
      setError('Please fill in both password fields.');
      return;
    }
    if (newPassword.length < 6) {
      setError('New password must be at least 6 characters.');
      return;
    }
    if (newPassword !== confirmNewPassword) {
      setError('New passwords do not match.');
      return;
    }

    setIsLoading(true);
    try {
      await changeUserPassword(currentPassword, newPassword);
      setCurrentPassword('');
      setNewPassword('');
      setConfirmNewPassword('');
      setSuccessMsg('Password changed successfully.');
    } catch (err) {
      setError(err.message || 'Could not change password.');
    } finally {
      setIsLoading(false);
    }
  }

  async function handleDeleteAccount() {
    setError('');
    setIsLoading(true);
    try {
      await deleteUserAccount();
      onAccountDeleted?.();
      onClose();
    } catch (err) {
      setError(err.message || 'Could not delete account.');
    } finally {
      setIsLoading(false);
    }
  }

  const usedPercent = storageStats
    ? Math.min(100, Math.round((storageStats.used_bytes / storageStats.max_bytes) * 100))
    : 0;

  return (
    <div className="auth-modal-backdrop" onClick={onClose}>
      <div
        className="auth-modal"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
      >
        {/* Header */}
        <div className="auth-modal-header">
          <div className="auth-brand-badge">
            {isAccountMode ? 'ACCOUNT SETTINGS' : 'FLOW GEN'}
          </div>
          <button
            className="auth-close-btn"
            onClick={onClose}
            aria-label="Close modal"
          >
            ✕
          </button>
        </div>

        {isAccountMode ? (
          <>
            {/* Storage Quota Card */}
            {storageStats && (
              <div className="account-storage-card">
                <div className="account-storage-row">
                  <span>Storage Quota</span>
                  <span className="account-storage-val">
                    {storageStats.used_mb} MB / {storageStats.max_mb} MB
                  </span>
                </div>
                <div className="account-storage-bar">
                  <div
                    className="account-storage-fill"
                    style={{ width: `${usedPercent}%` }}
                  />
                </div>
              </div>
            )}

            {/* Account Section Tabs */}
            <div className="auth-tabs">
              <button
                type="button"
                className={`auth-tab ${accountSection === 'profile' ? 'active' : ''}`}
                onClick={() => {
                  setAccountSection('profile');
                  setError('');
                  setSuccessMsg('');
                }}
              >
                Profile
              </button>
              <button
                type="button"
                className={`auth-tab ${accountSection === 'security' ? 'active' : ''}`}
                onClick={() => {
                  setAccountSection('security');
                  setError('');
                  setSuccessMsg('');
                }}
              >
                Password &amp; Danger
              </button>
            </div>

            {error && (
              <div className="auth-error-banner">
                <span>{error}</span>
              </div>
            )}
            {successMsg && (
              <div className="auth-success-banner">
                <span>{successMsg}</span>
              </div>
            )}

            {accountSection === 'profile' ? (
              <form onSubmit={handleProfileUpdate} className="auth-form">
                <div className="auth-field">
                  <label className="auth-label">Username</label>
                  <input
                    type="text"
                    className="auth-input"
                    value={username}
                    onChange={(e) => {
                      setUsername(e.target.value);
                      if (error) setError('');
                      if (successMsg) setSuccessMsg('');
                    }}
                    required
                  />
                </div>
                <div className="auth-field">
                  <label className="auth-label">Email</label>
                  <input
                    type="email"
                    className="auth-input"
                    value={email}
                    onChange={(e) => {
                      setEmail(e.target.value);
                      if (error) setError('');
                      if (successMsg) setSuccessMsg('');
                    }}
                    required
                  />
                </div>
                <button type="submit" className="auth-submit-btn" disabled={isLoading}>
                  {isLoading ? <span className="auth-loading-spinner" /> : 'Save Profile'}
                </button>
              </form>
            ) : (
              <>
                <form onSubmit={handlePasswordChange} className="auth-form">
                  <div className="auth-field">
                    <label className="auth-label">Current Password</label>
                    <input
                      type="password"
                      className="auth-input"
                      placeholder="••••••••"
                      value={currentPassword}
                      onChange={(e) => {
                        setCurrentPassword(e.target.value);
                        if (error) setError('');
                        if (successMsg) setSuccessMsg('');
                      }}
                      required
                    />
                  </div>
                  <div className="auth-field">
                    <label className="auth-label">New Password</label>
                    <input
                      type="password"
                      className="auth-input"
                      placeholder="At least 6 characters"
                      value={newPassword}
                      onChange={(e) => {
                        setNewPassword(e.target.value);
                        if (error) setError('');
                        if (successMsg) setSuccessMsg('');
                      }}
                      required
                    />
                  </div>
                  <div className="auth-field">
                    <label className="auth-label">Confirm New Password</label>
                    <input
                      type="password"
                      className="auth-input"
                      placeholder="••••••••"
                      value={confirmNewPassword}
                      onChange={(e) => {
                        setConfirmNewPassword(e.target.value);
                        if (error) setError('');
                        if (successMsg) setSuccessMsg('');
                      }}
                      required
                    />
                  </div>
                  <button type="submit" className="auth-submit-btn" disabled={isLoading}>
                    {isLoading ? <span className="auth-loading-spinner" /> : 'Update Password'}
                  </button>
                </form>

                <div className="account-danger-zone">
                  {!confirmDelete ? (
                    <button
                      type="button"
                      className="account-delete-btn"
                      onClick={() => setConfirmDelete(true)}
                      disabled={isLoading}
                    >
                      Delete Account &amp; Data
                    </button>
                  ) : (
                    <div className="account-delete-confirm">
                      <p>This permanently deletes your account and all analyzed projects.</p>
                      <div className="account-delete-actions">
                        <button
                          type="button"
                          className="account-cancel-btn"
                          onClick={() => setConfirmDelete(false)}
                          disabled={isLoading}
                        >
                          Cancel
                        </button>
                        <button
                          type="button"
                          className="account-delete-btn confirm"
                          onClick={handleDeleteAccount}
                          disabled={isLoading}
                        >
                          Confirm Delete
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              </>
            )}
          </>
        ) : (
          <>
            {/* Tab switch */}
            <div className="auth-tabs">
              <button
                type="button"
                className={`auth-tab ${activeTab === 'login' ? 'active' : ''}`}
                onClick={() => {
                  setActiveTab('login');
                  setError('');
                }}
              >
                Sign In
              </button>
              <button
                type="button"
                className={`auth-tab ${activeTab === 'register' ? 'active' : ''}`}
                onClick={() => {
                  setActiveTab('register');
                  setError('');
                }}
              >
                Create Account
              </button>
            </div>

            {/* Error message */}
            {error && (
              <div className="auth-error-banner">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <circle cx="12" cy="12" r="10" />
                  <line x1="12" y1="8" x2="12" y2="12" />
                  <line x1="12" y1="16" x2="12.01" y2="16" />
                </svg>
                <span>{error}</span>
              </div>
            )}

            {/* Form */}
            <form onSubmit={handleAuthSubmit} className="auth-form">
              <div className="auth-field">
                <label className="auth-label">
                  {activeTab === 'login' ? 'Username or Email' : 'Username'}
                </label>
                <input
                  type="text"
                  className="auth-input"
                  placeholder={activeTab === 'login' ? 'alex_dev or alex@example.com' : 'e.g. alex_dev'}
                  value={username}
                  onChange={(e) => {
                    setUsername(e.target.value);
                    if (error) setError('');
                  }}
                  autoFocus
                  required
                />
              </div>

              {activeTab === 'register' && (
                <div className="auth-field">
                  <label className="auth-label">Email</label>
                  <input
                    type="email"
                    className="auth-input"
                    placeholder="alex@example.com"
                    value={email}
                    onChange={(e) => {
                      setEmail(e.target.value);
                      if (error) setError('');
                    }}
                    required
                  />
                </div>
              )}

              <div className="auth-field">
                <label className="auth-label">Password</label>
                <input
                  type="password"
                  className="auth-input"
                  placeholder="••••••••"
                  value={password}
                  onChange={(e) => {
                    setPassword(e.target.value);
                    if (error) setError('');
                  }}
                  required
                />
              </div>

              {activeTab === 'register' && (
                <div className="auth-field">
                  <label className="auth-label">Confirm Password</label>
                  <input
                    type="password"
                    className="auth-input"
                    placeholder="••••••••"
                    value={confirmPassword}
                    onChange={(e) => {
                      setConfirmPassword(e.target.value);
                      if (error) setError('');
                    }}
                    required
                  />
                </div>
              )}

              <button
                type="submit"
                className="auth-submit-btn"
                disabled={isLoading}
              >
                {isLoading ? (
                  <span className="auth-loading-spinner" />
                ) : activeTab === 'login' ? (
                  'Sign In'
                ) : (
                  'Create Account'
                )}
              </button>
            </form>

            <div className="auth-footer-text">
              {activeTab === 'login' ? (
                <p>
                  Don't have an account?{' '}
                  <button
                    type="button"
                    className="auth-switch-link"
                    onClick={() => {
                      setActiveTab('register');
                      setError('');
                    }}
                  >
                    Sign up
                  </button>
                </p>
              ) : (
                <p>
                  Already have an account?{' '}
                  <button
                    type="button"
                    className="auth-switch-link"
                    onClick={() => {
                      setActiveTab('login');
                      setError('');
                    }}
                  >
                    Sign in
                  </button>
                </p>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
