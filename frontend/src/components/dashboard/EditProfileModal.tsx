import React, { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { User as UserIcon, X } from 'lucide-react';
import { Button } from '../ui/Button';
import { Alert } from '../ui/Alert';
import { apiClient } from '../../api/client';
import type { User } from '../../types';

interface EditProfileModalProps {
  isOpen: boolean;
  user: User | null;
  onClose: () => void;
  onSaved: (updated: User) => void;
}

export const EditProfileModal: React.FC<EditProfileModalProps> = ({
  isOpen,
  user,
  onClose,
  onSaved,
}) => {
  const [fullName, setFullName] = useState('');
  const [phoneNumber, setPhoneNumber] = useState('');
  const [locality, setLocality] = useState('');
  const [address, setAddress] = useState('');
  const [isSaving, setIsSaving] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    if (isOpen && user) {
      setFullName(user.full_name || '');
      setPhoneNumber(user.phone_number || '');
      setLocality(user.locality || '');
      setAddress(user.address || '');
      setErrorMsg(null);
    }
  }, [isOpen, user]);

  if (!isOpen || !user) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isSaving) return;

    const cleanName = fullName.trim();
    const cleanPhone = phoneNumber.trim();
    const cleanLocality = locality.trim();
    const cleanAddress = address.trim();

    if (cleanName.length > 100) {
      setErrorMsg('Full name must not exceed 100 characters.');
      return;
    }
    if (cleanPhone) {
      const digitsOnly = cleanPhone.replace(/[\s\-()+]/g, '');
      if (!/^\d{10,15}$/.test(digitsOnly)) {
        setErrorMsg('Phone number must contain between 10 and 15 digits.');
        return;
      }
    }
    if (cleanLocality.length > 100) {
      setErrorMsg('Locality must not exceed 100 characters.');
      return;
    }
    if (cleanAddress.length > 255) {
      setErrorMsg('Address must not exceed 255 characters.');
      return;
    }

    setIsSaving(true);
    setErrorMsg(null);
    try {
      const updated = await apiClient.patch<User>('/users/me', {
        full_name: cleanName || null,
        phone_number: cleanPhone || null,
        locality: cleanLocality || null,
        address: cleanAddress || null,
      });
      onSaved(updated);
      onClose();
    } catch (err: any) {
      const msg =
        err?.detail ||
        err?.response?.data?.detail ||
        err?.message ||
        'Unable to update profile. Please try again.';
      setErrorMsg(typeof msg === 'string' ? msg : 'Invalid profile values.');
    } finally {
      setIsSaving(false);
    }
  };

  const modalContent = (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="edit-profile-modal-title"
      style={{
        position: 'fixed',
        inset: 0,
        backgroundColor: 'rgba(15, 23, 42, 0.55)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '1rem',
        zIndex: 9999,
      }}
    >
      <form
        onSubmit={handleSubmit}
        style={{
          backgroundColor: '#FFFFFF',
          borderRadius: '16px',
          width: 'min(100%, 480px)',
          overflow: 'hidden',
          boxShadow: '0 20px 50px rgba(6, 51, 33, 0.22)',
          border: '1px solid #D5E3D7',
        }}
      >
        <div
          style={{
            backgroundColor: '#063321',
            color: '#FFFFFF',
            padding: '1rem 1.35rem',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.55rem' }}>
            <UserIcon size={18} />
            <h3 id="edit-profile-modal-title" style={{ margin: 0, fontSize: '1.05rem', fontWeight: 750 }}>
              Edit Profile
            </h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={isSaving}
            aria-label="Close edit profile dialog"
            style={{
              background: 'transparent',
              border: 'none',
              color: '#FFFFFF',
              cursor: isSaving ? 'not-allowed' : 'pointer',
              padding: '4px',
              display: 'inline-flex',
            }}
          >
            <X size={18} />
          </button>
        </div>

        <div style={{ padding: '1.25rem 1.35rem', display: 'flex', flexDirection: 'column', gap: '0.9rem' }}>
          {errorMsg && <Alert type="danger">{errorMsg}</Alert>}

          {/* Read-only identity context */}
          <div
            style={{
              backgroundColor: '#F8FAFC',
              borderRadius: '10px',
              border: '1px solid #E2E8F0',
              padding: '0.7rem 0.9rem',
              fontSize: '0.82rem',
              color: '#475569',
              display: 'flex',
              flexDirection: 'column',
              gap: '0.2rem',
            }}
          >
            <div>
              <strong>Email (Login / OTP):</strong> {user.email}
            </div>
            <div>
              <strong>Role:</strong> {user.role.replace(/_/g, ' ')}
              {user.official_id ? ` · ID: ${user.official_id}` : ''}
            </div>
          </div>

          <div>
            <label htmlFor="ep-full-name" style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.3rem' }}>
              Full Name
            </label>
            <input
              id="ep-full-name"
              type="text"
              maxLength={100}
              value={fullName}
              onChange={(e) => setFullName(e.target.value)}
              placeholder="Enter your full name"
              disabled={isSaving}
              style={{ width: '100%', padding: '0.55rem 0.75rem', borderRadius: '10px', border: '1px solid #CBD5E1', fontSize: '0.9rem', boxSizing: 'border-box' }}
            />
          </div>

          <div>
            <label htmlFor="ep-phone" style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.3rem' }}>
              Phone Number
            </label>
            <input
              id="ep-phone"
              type="tel"
              maxLength={20}
              value={phoneNumber}
              onChange={(e) => setPhoneNumber(e.target.value)}
              placeholder="10 to 15 digits"
              disabled={isSaving}
              style={{ width: '100%', padding: '0.55rem 0.75rem', borderRadius: '10px', border: '1px solid #CBD5E1', fontSize: '0.9rem', boxSizing: 'border-box' }}
            />
          </div>

          <div>
            <label htmlFor="ep-locality" style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.3rem' }}>
              Locality (optional)
            </label>
            <input
              id="ep-locality"
              type="text"
              maxLength={100}
              value={locality}
              onChange={(e) => setLocality(e.target.value)}
              placeholder="Neighborhood or landmark"
              disabled={isSaving}
              style={{ width: '100%', padding: '0.55rem 0.75rem', borderRadius: '10px', border: '1px solid #CBD5E1', fontSize: '0.9rem', boxSizing: 'border-box' }}
            />
          </div>

          <div>
            <label htmlFor="ep-address" style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.3rem' }}>
              Address (optional)
            </label>
            <textarea
              id="ep-address"
              rows={2}
              maxLength={255}
              value={address}
              onChange={(e) => setAddress(e.target.value)}
              placeholder="Street or house address"
              disabled={isSaving}
              style={{ width: '100%', padding: '0.55rem 0.75rem', borderRadius: '10px', border: '1px solid #CBD5E1', fontSize: '0.9rem', fontFamily: 'inherit', boxSizing: 'border-box' }}
            />
          </div>

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '0.65rem', marginTop: '0.4rem' }}>
            <Button type="button" variant="secondary" onClick={onClose} disabled={isSaving}>
              Cancel
            </Button>
            <Button
              type="submit"
              disabled={isSaving}
              style={{ backgroundColor: '#063321', borderColor: '#063321', color: '#FFFFFF' }}
            >
              {isSaving ? 'Saving...' : 'Save Changes'}
            </Button>
          </div>
        </div>
      </form>
    </div>
  );

  return typeof document !== 'undefined'
    ? createPortal(modalContent, document.body)
    : modalContent;
};
