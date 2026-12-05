package com.stt.mobile;

import android.content.Context;

import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.channels.FileLock;
import java.nio.channels.OverlappingFileLockException;

/** Prevents a restarted controller from changing models still in use by the worker. */
final class RecognitionLease implements AutoCloseable {
    private final RandomAccessFile file;
    private final FileLock lock;

    private RecognitionLease(RandomAccessFile file, FileLock lock) {
        this.file = file;
        this.lock = lock;
    }

    static RecognitionLease acquire(Context context) throws IOException {
        File path = new File(context.getNoBackupFilesDir(), "recognition-model.lock");
        RandomAccessFile file = new RandomAccessFile(path, "rw");
        try {
            FileLock lock = file.getChannel().tryLock();
            if (lock == null) throw new IOException("识别进程仍在使用模型");
            return new RecognitionLease(file, lock);
        } catch (IOException | OverlappingFileLockException error) {
            file.close();
            if (error instanceof IOException) throw (IOException) error;
            throw new IOException("识别进程仍在使用模型", error);
        }
    }

    @Override
    public void close() throws IOException {
        try {
            lock.release();
        } finally {
            file.close();
        }
    }
}
