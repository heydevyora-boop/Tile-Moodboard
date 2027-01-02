/**
 * A tile's picture for the floor plans, read out of Google Drive.
 *
 * The extractor uploads with the service account and shares nothing, so
 * the public address of most pictures answers with a sign-in page. The
 * studio's own Google login does not help either: with the default
 * drive.file scope it only sees files it made itself. So every login this
 * deployment has is asked in turn, and what each one answered is kept.
 */

import { google } from 'googleapis';
import { config } from '@config/index';
import { isRealImageBuffer } from '@utils/fileSignature';
import { logger } from '@utils/logger';
import { parseServiceAccountJson } from '@services/googleDrive.service';
import { getOAuthClient, isOAuthAuthorized } from '@services/googleOAuth.service';

export interface Picture { bytes: Buffer; mimeType: string }

/** Vercel refuses a reply over 4.5 MB. */
export const MAX_PICTURE_BYTES = 4_300_000;
const WAIT_MS = 8_000;

/** One Google login, as little of it as is used here. */
export interface DriveLogin {
  name: string;
  about(fileId: string): Promise<{ size?: string | null; thumbnailLink?: string | null; trashed?: boolean | null }>;
  download(fileId: string): Promise<Buffer>;
  /** A thumbnail of a private file has to be asked for with the login too. */
  token(): Promise<string | null | undefined>;
}

const SCOPES = ['https://www.googleapis.com/auth/drive.readonly'];

function login(name: string, auth: Awaited<ReturnType<typeof getOAuthClient>> | InstanceType<typeof google.auth.GoogleAuth>): DriveLogin {
  const drive = google.drive({ version: 'v3', auth });
  return {
    name,
    about: async (fileId) => (await drive.files.get({ fileId, fields: 'size,thumbnailLink,trashed', supportsAllDrives: true }, { timeout: WAIT_MS })).data,
    download: async (fileId) => Buffer.from((await drive.files.get({ fileId, alt: 'media', supportsAllDrives: true }, { responseType: 'arraybuffer', timeout: WAIT_MS })).data as unknown as ArrayBuffer),
    token: async () => {
      const got = await auth.getAccessToken();
      return typeof got === 'string' ? got : got?.token;
    },
  };
}

let serviceAccount: DriveLogin | null = null;

/** The service account first: it is the one that uploaded the catalog. */
async function logins(): Promise<DriveLogin[]> {
  const all: DriveLogin[] = [];
  const { serviceAccountJson, serviceAccountKeyPath } = config.google;
  if (!serviceAccount && (serviceAccountJson || serviceAccountKeyPath)) {
    try {
      serviceAccount = login('service account', new google.auth.GoogleAuth({
        scopes: SCOPES,
        ...(serviceAccountKeyPath ? { keyFile: serviceAccountKeyPath } : { credentials: parseServiceAccountJson(serviceAccountJson as string) }),
      }));
    } catch (error) {
      logger.warn(`Floor plan pictures: the service account cannot be used (${(error as Error).message})`);
    }
  }
  if (serviceAccount) all.push(serviceAccount);
  if (await isOAuthAuthorized()) all.push(login('studio login', await getOAuthClient()));
  return all;
}

async function fetchPicture(url: string, token?: string | null): Promise<Picture | null> {
  try {
    const answer = await fetch(url, {
      signal: AbortSignal.timeout(WAIT_MS),
      headers: { accept: 'image/webp,image/png,image/jpeg,*/*', ...(token ? { authorization: `Bearer ${token}` } : {}) },
    });
    if (!answer.ok) return null;
    const bytes = Buffer.from(await answer.arrayBuffer());
    // For a file it will not serve Drive sends a sign-in page, with a 200.
    return bytes.length <= MAX_PICTURE_BYTES && isRealImageBuffer(bytes) ? { bytes, mimeType: typeOf(bytes) } : null;
  } catch {
    return null;
  }
}

const typeOf = (bytes: Buffer) => (bytes[0] === 0x89 ? 'image/png' : bytes[0] === 0x52 ? 'image/webp' : 'image/jpeg');

/** The picture, or in plain words why there is none. */
export async function drivePicture(fileId: string, width = 1600, using?: DriveLogin[]): Promise<Picture | string> {
  const open = await fetchPicture(`https://drive.google.com/thumbnail?id=${encodeURIComponent(fileId)}&sz=w${width}`);
  if (open) return open;

  const all = using ?? await logins();
  if (!all.length) return 'This tile’s picture is private in Google Drive, and this site has no Google Drive login to open it with.';
  const said: string[] = [];
  let tooBig = false;
  for (const drive of all) {
    try {
      const file = await drive.about(fileId);
      if (file.thumbnailLink) {
        const link = file.thumbnailLink.replace(/=s\d+$/, `=s${width}`);
        const small = await fetchPicture(link) ?? await fetchPicture(link, await drive.token());
        if (small) return small;
      }
      if (Number(file.size) > MAX_PICTURE_BYTES) { tooBig = true; said.push(`${drive.name}: ${file.size} bytes and no thumbnail`); continue; }
      const bytes = await drive.download(fileId);
      if (bytes.length <= MAX_PICTURE_BYTES && isRealImageBuffer(bytes)) return { bytes, mimeType: typeOf(bytes) };
      said.push(`${drive.name}: not a picture that can be shown`);
    } catch (error) {
      said.push(`${drive.name}: ${(error as Error).message}`);
    }
  }
  logger.warn(`Floor plan pictures: Drive file ${fileId} could not be read. ${said.join(' | ')}`);
  return tooBig
    ? 'This tile’s picture in Google Drive is too large to show, and Drive has no smaller copy of it.'
    : 'Google Drive did not let this site open this tile’s picture: the file was deleted, or it is not shared with this site.';
}
