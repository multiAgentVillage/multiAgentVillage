import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { AppProviders } from './app/providers';
import { AppErrorBoundary } from './components/AppErrorBoundary';
import '@fontsource/fusion-pixel-10px-proportional-sc';
import './styles/global.css';
import './styles/garden.css';

const root = document.getElementById('root');
if (!root) throw new Error('Missing application root element');

createRoot(root).render(
  <StrictMode>
    <AppProviders>
      <AppErrorBoundary scope="app">
        <App />
      </AppErrorBoundary>
    </AppProviders>
  </StrictMode>,
);
