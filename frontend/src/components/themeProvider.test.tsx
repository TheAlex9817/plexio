import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { ThemeProvider, useTheme } from '@/components/themeProvider.tsx';
import { ThemeToggle } from '@/components/themeToggle.tsx';

function ThemeProbe() {
  const { theme } = useTheme();
  return <span data-testid="theme">{theme}</span>;
}

const renderWithProvider = (children: React.ReactNode) =>
  render(<ThemeProvider>{children}</ThemeProvider>);

describe('ThemeProvider', () => {
  beforeEach(() => {
    Object.defineProperty(window, 'matchMedia', {
      writable: true,
      value: (query: string) => ({
        matches: true,
        media: query,
        onchange: null,
        addListener: () => undefined,
        removeListener: () => undefined,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
        dispatchEvent: () => false,
      }),
    });
  });

  it('defaults to system and applies the system dark theme', () => {
    renderWithProvider(<ThemeProbe />);
    expect(screen.getByTestId('theme')).toHaveTextContent('system');
    expect(document.documentElement).toHaveClass('dark');
  });

  it('reads the initial theme from localStorage', () => {
    window.localStorage.setItem('vite-ui-theme', 'light');
    renderWithProvider(<ThemeProbe />);
    expect(screen.getByTestId('theme')).toHaveTextContent('light');
    expect(document.documentElement).toHaveClass('light');
  });

  it('persists and applies a theme chosen through the toggle', () => {
    window.localStorage.setItem('vite-ui-theme', 'light');
    renderWithProvider(
      <>
        <ThemeProbe />
        <ThemeToggle />
      </>,
    );

    fireEvent.click(screen.getByRole('button'));

    expect(window.localStorage.getItem('vite-ui-theme')).toBe('dark');
    expect(screen.getByTestId('theme')).toHaveTextContent('dark');
    expect(document.documentElement).toHaveClass('dark');
  });
});
