import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { z } from 'zod';

const SCRAPER_URL = (process.env.WEB_SCRAPER_URL || 'http://web-scraper:8000').replace(/\/+$/, '');
const API_KEY = process.env.WEB_SCRAPER_API_KEY || '';
const MAX_CHARS = Number(process.env.WEB_FETCH_MAX_CHARS || 30000);

const server = new McpServer({
  name: 'sparkstack-web-fetch',
  version: '1.0.0',
});

server.registerTool(
  'fetch_url',
  {
    title: 'Fetch URL',
    description:
      'Open a specific http(s) URL with the local page reader and return its title, final URL and extracted markdown content. Use this to read a page the user linked or to inspect a specific page found in search results. Handles both HTML pages and PDF documents (including arXiv paper URLs). The bash/code sandbox has no network; use this tool instead.',
    inputSchema: {
      url: z.string().describe('Full http(s) URL to open'),
    },
  },
  async ({ url }) => {
    let parsed;
    try {
      parsed = new URL(url);
    } catch {
      return { isError: true, content: [{ type: 'text', text: `Invalid URL: ${url}` }] };
    }
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return {
        isError: true,
        content: [{ type: 'text', text: `Only http(s) URLs are supported: ${url}` }],
      };
    }

    let res;
    try {
      res = await fetch(`${SCRAPER_URL}/v2/scrape`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(API_KEY ? { Authorization: `Bearer ${API_KEY}` } : {}),
        },
        body: JSON.stringify({ url: parsed.toString(), timeout: 20000 }),
        signal: AbortSignal.timeout(30000),
      });
    } catch (err) {
      return {
        isError: true,
        content: [
          {
            type: 'text',
            text: `Could not reach the local page reader: ${err?.message ?? String(err)}`,
          },
        ],
      };
    }

    let body;
    try {
      body = await res.json();
    } catch {
      return {
        isError: true,
        content: [{ type: 'text', text: `Page reader returned HTTP ${res.status}` }],
      };
    }

    if (!res.ok || !body?.success) {
      return {
        isError: true,
        content: [
          {
            type: 'text',
            text: `Fetch failed for ${url}: ${body?.error || `HTTP ${res.status}`}`,
          },
        ],
      };
    }

    const data = body.data ?? {};
    const markdown = String(data.markdown ?? '').trim();
    const title = data.metadata?.title || '';
    const finalUrl = data.metadata?.sourceURL || parsed.toString();
    if (!markdown) {
      return {
        isError: true,
        content: [{ type: 'text', text: `No readable content extracted from ${finalUrl}` }],
      };
    }

    const clipped =
      markdown.length > MAX_CHARS
        ? `${markdown.slice(0, MAX_CHARS)}\n\n[truncated at ${MAX_CHARS} characters]`
        : markdown;
    const header = [`URL: ${finalUrl}`, ...(title ? [`Title: ${title}`] : [])].join('\n');
    return {
      content: [{ type: 'text', text: `${header}\n\n${clipped}` }],
    };
  },
);

const transport = new StdioServerTransport();
await server.connect(transport);
