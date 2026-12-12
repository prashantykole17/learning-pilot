import logging
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from urllib.request import urlopen


MODEL_DIRECTORY = Path(__file__).resolve().parent.parent / 'runtime' / 'semantic-model'
REVISION = '1110a243fdf4706b3f48f1d95db1a4f5529b4d41'
MODEL_FILES = {'tokenizer.json': 'tokenizer.json', 'model.onnx': 'onnx/model.onnx'}


class LocalEncoder:
    version = f'all-MiniLM-L6-v2:{REVISION}:mean-pooling-v1'

    def __init__(self, directory):
        import numpy
        import onnxruntime
        from tokenizers import Tokenizer

        self.numpy = numpy
        self.tokenizer = Tokenizer.from_file(str(directory / 'tokenizer.json'))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding()
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = onnxruntime.InferenceSession(str(directory / 'model.onnx'), options,
                                                     providers=['CPUExecutionProvider'])

    def encode(self, texts):
        encoded = self.tokenizer.encode_batch(texts)
        inputs = {
            'input_ids': self.numpy.asarray([item.ids for item in encoded], dtype='int64'),
            'attention_mask': self.numpy.asarray([item.attention_mask for item in encoded], dtype='int64'),
            'token_type_ids': self.numpy.asarray([item.type_ids for item in encoded], dtype='int64'),
        }
        try:
            tokens, = self.session.run(['last_hidden_state'], inputs)
        except Exception as error:
            raise RuntimeError('The local embedding model could not encode the text.') from error
        mask = inputs['attention_mask'][..., None]
        pooled = (tokens * mask).sum(axis=1) / mask.sum(axis=1)
        return (pooled / self.numpy.linalg.norm(pooled, axis=1, keepdims=True)).tolist()


def load_local_encoder(directory=MODEL_DIRECTORY):
    if all((directory / name).is_file() for name in MODEL_FILES):
        try:
            return LocalEncoder(directory)
        except Exception as error:
            logging.warning('Local embedding model could not load. Using keyword search. %s', error)
    return None


def download_model(directory=MODEL_DIRECTORY):
    """One-time installation. Regular app startup and inference use local files."""
    directory.mkdir(parents=True, exist_ok=True)
    base = f'https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/{REVISION}'
    for name, source in MODEL_FILES.items():
        target = directory / name
        if target.is_file():
            continue
        partial = None
        try:
            with NamedTemporaryFile(dir=directory, delete=False) as download:
                partial = Path(download.name)
                with urlopen(f'{base}/{source}?download=true', timeout=45) as response:
                    copyfileobj(response, download)
            partial.replace(target)
        finally:
            if partial is not None:
                partial.unlink(missing_ok=True)


if __name__ == '__main__':
    download_model()
    if load_local_encoder() is None:
        raise SystemExit('Could not load the local model. Install requirements-semantic.txt and retry.')
    print(f'Local semantic model ready in {MODEL_DIRECTORY}')
