"""Move chunk vectors from raw float32 bytes (bytea) into a pgvector `vector` column.

Every existing vector is copied and checked: the float32 bytes read back from the new column
must hash to the stored vector_sha256, or the migration stops and nothing changes.
The `vector` extension must already exist (created once by a superuser in this database and in
template1, so test databases have it too); CREATE EXTENSION IF NOT EXISTS is then a no-op.
"""
import hashlib

import numpy as np
import pgvector.django
from django.db import migrations
from pgvector.django import VectorExtension


def copy_vectors(apps, schema_editor):
    ChunkEmbedding = apps.get_model("core", "ChunkEmbedding")
    for e in ChunkEmbedding.objects.all().iterator():
        values = np.frombuffer(bytes(e.vector), dtype=np.float32)
        if hashlib.sha256(values.tobytes()).hexdigest() != e.vector_sha256:
            raise RuntimeError(f"ChunkEmbedding {e.id}: stored bytes do not match vector_sha256")
        e.embedding = values
        e.save(update_fields=["embedding"])
    for e in ChunkEmbedding.objects.all().iterator():              # read back and verify
        back = np.asarray(e.embedding, dtype=np.float32)
        if back.shape != (e.dims,) or hashlib.sha256(back.tobytes()).hexdigest() != e.vector_sha256:
            raise RuntimeError(f"ChunkEmbedding {e.id}: pgvector copy failed verification")


def copy_back(apps, schema_editor):
    ChunkEmbedding = apps.get_model("core", "ChunkEmbedding")
    for e in ChunkEmbedding.objects.all().iterator():
        e.vector = np.asarray(e.embedding, dtype=np.float32).tobytes()
        e.save(update_fields=["vector"])


class Migration(migrations.Migration):
    dependencies = [("core", "0005_query_records")]

    operations = [
        VectorExtension(),
        migrations.AddField(
            model_name="chunkembedding", name="embedding",
            field=pgvector.django.VectorField(null=True,
                                              help_text="pgvector column; length = dims (model setting)"),
        ),
        migrations.RunPython(copy_vectors, copy_back),
        migrations.RemoveField(model_name="chunkembedding", name="vector"),
        migrations.AlterField(
            model_name="chunkembedding", name="embedding",
            field=pgvector.django.VectorField(help_text="pgvector column; length = dims (model setting)"),
        ),
    ]
