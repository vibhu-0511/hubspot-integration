// hubspot.js
//
// HubspotIntegration — postMessage handoff with popup-closed polling
// fallback. The OAuth callback HTML emits a window.opener.postMessage(...)
// call after credentials are written to Redis; the parent listens and
// fetches /credentials on receipt. The polling timer is only used in
// environments where COOP headers strip window.opener and the
// postMessage never arrives.

import { useEffect, useRef, useState } from 'react';
import { Box, Button, CircularProgress } from '@mui/material';
import axios from 'axios';

const BACKEND = 'http://localhost:8000';

export const HubspotIntegration = ({ user, org, integrationParams, setIntegrationParams }) => {
    const [isConnected, setIsConnected] = useState(false);
    const [isConnecting, setIsConnecting] = useState(false);
    const popupRef = useRef(null);
    const pollRef = useRef(null);

    const fetchCredentials = async () => {
        try {
            const fd = new FormData();
            fd.append('user_id', user);
            fd.append('org_id', org);
            const resp = await axios.post(
                `${BACKEND}/integrations/hubspot/credentials`,
                fd,
            );
            const credentials = resp.data;
            if (credentials?.access_token) {
                setIsConnected(true);
                setIntegrationParams((prev) => ({
                    ...prev,
                    credentials,
                    type: 'HubSpot',
                }));
            }
        } catch (e) {
            alert(e?.response?.data?.detail || 'Failed to fetch HubSpot credentials');
        } finally {
            setIsConnecting(false);
        }
    };

    // postMessage handoff from the OAuth callback HTML.
    useEffect(() => {
        const handler = (event) => {
            if (event.origin !== window.location.origin) return;
            if (event.data?.source !== 'vectorshift-oauth') return;
            if (event.data?.provider !== 'hubspot') return;
            if (pollRef.current) {
                window.clearInterval(pollRef.current);
                pollRef.current = null;
            }
            fetchCredentials();
        };
        window.addEventListener('message', handler);
        return () => window.removeEventListener('message', handler);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [user, org]);

    const handleConnectClick = async () => {
        try {
            setIsConnecting(true);
            const fd = new FormData();
            fd.append('user_id', user);
            fd.append('org_id', org);
            const resp = await axios.post(
                `${BACKEND}/integrations/hubspot/authorize`,
                fd,
            );
            const authURL = resp.data;
            popupRef.current = window.open(
                authURL,
                'HubSpot Authorization',
                'width=620,height=720',
            );

            // Polling fallback — only fires if postMessage didn't arrive
            // (COOP headers, missing window.opener, etc.).
            pollRef.current = window.setInterval(() => {
                if (popupRef.current?.closed) {
                    window.clearInterval(pollRef.current);
                    pollRef.current = null;
                    fetchCredentials();
                }
            }, 400);
        } catch (e) {
            setIsConnecting(false);
            alert(e?.response?.data?.detail || 'Failed to start HubSpot OAuth');
        }
    };

    useEffect(() => {
        setIsConnected(!!integrationParams?.credentials);
    }, [integrationParams?.credentials]);

    return (
        <Box sx={{ mt: 2 }}>
            Parameters
            <Box display="flex" alignItems="center" justifyContent="center" sx={{ mt: 2 }}>
                <Button
                    variant="contained"
                    onClick={isConnected ? () => {} : handleConnectClick}
                    color={isConnected ? 'success' : 'primary'}
                    disabled={isConnecting}
                    style={{
                        pointerEvents: isConnected ? 'none' : 'auto',
                        cursor: isConnected ? 'default' : 'pointer',
                        opacity: isConnected ? 1 : undefined,
                    }}
                >
                    {isConnected
                        ? 'HubSpot Connected'
                        : isConnecting
                        ? <CircularProgress size={20} />
                        : 'Connect to HubSpot'}
                </Button>
            </Box>
        </Box>
    );
};
