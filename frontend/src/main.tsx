import React from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { captureTokenFromHash } from "./api";
import "./index.css";

captureTokenFromHash();
createRoot(document.getElementById("root")!).render(<React.StrictMode><App /></React.StrictMode>);
