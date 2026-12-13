import { Component, type ReactNode } from "react";
import { ErrorBox, TopBar } from "./ui";

export default class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidMount() {
    // A new route is a fresh start: clear the error when the user navigates away from it.
    window.addEventListener("hashchange", this.reset);
  }

  componentWillUnmount() {
    window.removeEventListener("hashchange", this.reset);
  }

  reset = () => this.setState({ error: null });

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="grid-paper flex min-h-full flex-col">
        <TopBar />
        <main className="mx-auto w-full max-w-3xl p-6">
          <h1 className="sr-only">Something went wrong</h1>
          <ErrorBox message="This screen failed to display." details={[this.state.error.message]} />
          <p className="mt-4 text-sm text-ink-2">
            The audit itself is unaffected. <a className="text-cobalt underline" href="#/">Start again</a> or reload the page.
          </p>
        </main>
      </div>
    );
  }
}
