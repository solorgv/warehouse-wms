import React, { useEffect, useState } from 'react';
import { Camera, Download, FileText, ImagePlus, Maximize2, X } from 'lucide-react';
import { Row, date } from '../lib/model';
type Props = {
  entityType: string;
  entityId: string;
  data: Row;
  request: (url: string, body?: Row) => Promise<any>;
  items?: Row[];
  readOnly?: boolean;
  onChanged?: () => void;
};
export default function MediaGallery({
  entityType,
  entityId,
  data,
  request,
  items,
  readOnly,
  onChanged,
}: Props) {
  const [files, setFiles] = useState<Row[]>(items || []),
    [lightbox, setLightbox] = useState<Row | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [caption, setCaption] = useState('');
  const canWrite =
    !readOnly &&
    data.permissions.includes('media.write') &&
    (entityType === 'product'
      ? data.permissions.includes('products.write') ||
        data.permissions.includes('catalog.measure') ||
        data.permissions.includes('receipt.post')
      : entityType === 'document'
        ? data.permissions.includes('files.write')
        : true);
  async function load() {
    try {
      const r = await request(
        'media?entity_type=' + entityType + '&entity_id=' + encodeURIComponent(entityId),
      );
      setFiles(r.items);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  useEffect(() => {
    if (items !== undefined) setFiles(items);
    else load();
  }, [entityType, entityId, items]);
  async function upload(file: File | undefined, category = 'photo') {
    if (!file) return;
    setBusy(true);
    setError('');
    try {
      if (file.size > 8_000_000) throw Error('Размер файла — не больше 8 МБ');
      const content = await new Promise<string>((resolve, reject) => {
        const r = new FileReader();
        r.onload = () => resolve(String(r.result).split(',')[1]);
        r.onerror = () => reject(Error('Не удалось прочитать файл'));
        r.readAsDataURL(file);
      });
      await request('command', {
        action: 'media.upload',
        command_id: crypto.randomUUID(),
        entity_type: entityType,
        entity_id: entityId,
        category,
        name: file.name,
        caption,
        data: content,
      });
      setCaption('');
      await load();
      onChanged?.();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const photos = files.filter((f) => f.category === 'photo'),
    documents = files.filter((f) => f.category !== 'photo');
  return (
    <div className="media-gallery">
      <div className="photo-grid">
        {photos.map((photo) => (
          <button
            type="button"
            className="photo-tile"
            key={photo.id}
            onClick={() => setLightbox(photo)}
            aria-label={'Открыть фото ' + (photo.caption || photo.name)}
          >
            <img
              src={photo.thumbnail_url || photo.url}
              alt={photo.caption || photo.name}
              loading="lazy"
            />
            <span>
              <Maximize2 size={14} />
              {photo.caption || photo.name}
            </span>
            {photo.archived === 1 && <small>Сохранено в истории</small>}
          </button>
        ))}
      </div>
      {!photos.length && (
        <div className="photo-empty">
          <Camera size={29} />
          <span>Фотографии пока не добавлены</span>
        </div>
      )}
      {documents.length > 0 && (
        <div className="media-documents">
          {documents.map((file) => (
            <a className="file-item" href={file.url} key={file.id}>
              <FileText size={19} />
              <span>
                {file.caption || file.name}
                <small>{date(file.created)}</small>
              </span>
              <Download size={16} />
            </a>
          ))}
        </div>
      )}
      {canWrite && (
        <div className="photo-upload">
          <label>
            Подпись к следующему файлу
            <input
              maxLength={1000}
              value={caption}
              onChange={(e) => setCaption(e.target.value)}
              placeholder="Например, вид упаковки и этикетки"
            />
          </label>
          <div className="photo-upload-buttons">
            <label className={'button ' + (busy ? 'disabled' : '')}>
              <ImagePlus size={16} />
              {busy ? 'Загружаем…' : 'Добавить фото'}
              <input
                type="file"
                accept="image/jpeg,image/png,image/webp"
                disabled={busy}
                onChange={(e) => {
                  upload(e.target.files?.[0]);
                  e.target.value = '';
                }}
              />
            </label>
            <label className="button">
              <Camera size={16} />
              Камера ТСД
              <input
                type="file"
                accept="image/*"
                capture="environment"
                disabled={busy}
                onChange={(e) => {
                  upload(e.target.files?.[0]);
                  e.target.value = '';
                }}
              />
            </label>
            {data.permissions.includes('files.write') && (
              <label className="button">
                <FileText size={16} />
                Документ PDF
                <input
                  type="file"
                  accept="application/pdf"
                  disabled={busy}
                  onChange={(e) => {
                    upload(e.target.files?.[0], 'document');
                    e.target.value = '';
                  }}
                />
              </label>
            )}
          </div>
          <small>Фото JPEG, PNG, WebP и документы PDF · до 8 МБ</small>
        </div>
      )}
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {lightbox && (
        <div
          className="photo-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label="Просмотр фотографии"
          tabIndex={-1}
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.stopPropagation();
              setLightbox(null);
            }
          }}
          onClick={(e) => {
            if (e.target === e.currentTarget) setLightbox(null);
          }}
        >
          <button
            autoFocus
            className="icon-button"
            aria-label="Закрыть фотографию"
            onClick={() => setLightbox(null)}
          >
            <X />
          </button>
          <img src={lightbox.url} alt={lightbox.caption || lightbox.name} />
          <div>
            <b>{lightbox.caption || lightbox.name}</b>
            <span>
              {lightbox.width} × {lightbox.height} · {date(lightbox.created)}
            </span>
            <a href={lightbox.url} target="_blank" rel="noreferrer">
              Открыть оригинал <Maximize2 size={15} />
            </a>
          </div>
        </div>
      )}
    </div>
  );
}
